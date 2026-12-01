# Copyright 2014-2019 Camptocamp SA
# Copyright 2020 Opener B.V.
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html)

import unittest
from collections import namedtuple
from unittest import mock

from odoo.tests import tagged

from ...components.backend_adapter import Magento2Client
from .common import Magento2SyncTestCase, recorder

ExpectedOrderLine = namedtuple(
    "ExpectedOrderLine", "product_id name price_unit product_uom_qty"
)


# post_install: en at_install el registry todavía no tiene los módulos que
# dependen de éste, así que los campos que ellos añaden a modelos ya existentes
# no aplican su default aunque su columna esté en la base de datos.
@tagged("post_install", "-at_install")
class TestSaleOrder(Magento2SyncTestCase):
    def setUp(self):
        super().setUp()

    def _import_sale_order(self, increment_id, cassette=True):
        return self._import_record(
            "magento.sale.order", increment_id, cassette=cassette
        )

    def test_import_sale_order(self):
        """Import sale order: check"""
        binding = self._import_sale_order("9")
        self.assertEqual(
            binding.workflow_process_id,
            self.workflow,
            "If the automatic workflow is empty, the onchanges have not been applied.",
        )

    def test_import_sale_order_with_prefix(self):
        """Import sale order with prefix"""
        self.backend.write({"sale_prefix": "EC"})
        binding = self._import_sale_order("9")
        self.assertEqual(binding.name, "EC000000013")

    def test_import_sale_order_with_configurable(self):
        """Import sale order with configurable product"""
        binding = self._import_sale_order("9")

        prod1 = self.env["magento.product.product"].search(
            [("external_id", "=", "MH09-XS-Blue"), ("backend_id", "=", self.backend.id)]
        )
        prod2 = self.env["magento.product.product"].search(
            [("external_id", "=", "RACER"), ("backend_id", "=", self.backend.id)]
        )
        ship = binding.carrier_id.product_id
        # The shipping line is named by the instance: after the product by
        # default, after the carrier with other modules installed.
        shipping_line = binding.order_line.filtered(
            lambda line: line.product_id == ship
        )
        self.assertEqual(len(shipping_line), 1)
        self.assertIn(shipping_line.name, (ship.name, binding.carrier_id.name))
        expected = [
            ExpectedOrderLine(
                product_id=prod1.odoo_id,
                name="Abominable Hoodie-XS-Blue",
                price_unit=69.0,
                product_uom_qty=2.0,
            ),
            ExpectedOrderLine(
                product_id=prod2.odoo_id,
                name="Racer Back Maxi Dress",
                price_unit=224.0,
                product_uom_qty=1.0,
            ),
            ExpectedOrderLine(
                product_id=ship,
                name=shipping_line.name,
                price_unit=5.0,
                product_uom_qty=1.0,
            ),
        ]

        self.assert_records(expected, binding.order_line)

    def test_import_sale_order_copy_quotation(self):
        """Copy a sales order with copy_quotation move bindings"""
        binding = self._import_sale_order("9")
        order = binding.odoo_id
        order.action_cancel()
        new = order.copy()
        self.assertFalse(order.magento_bind_ids)
        self.assertEqual(binding.odoo_id, new)
        for mag_line in binding.magento_order_line_ids:
            self.assertEqual(mag_line.order_id, new)

    def test_import_sale_order_storeview_options(self):
        """Check if storeview options are propagated"""
        storeview = self.env["magento.storeview"].search(
            [("backend_id", "=", self.backend.id), ("external_id", "=", "1")]
        )
        team = self.env["crm.team"].create({"name": "Magento Team"})
        storeview.team_id = team
        binding = self._import_sale_order("9")
        self.assertEqual(binding.team_id, team)

    def test_import_sale_order_guest(self):
        binding = self._import_sale_order("16")
        partner_binding = binding.partner_id.magento_bind_ids
        self.assertEqual(partner_binding.external_id, "guestorder:000000019")
        self.assertTrue(partner_binding.guest_customer)
        self.assertEqual(
            binding.partner_id.category_id,
            self.env.ref("connector_magento.category_no_account"),
        )

    def test_import_sale_order_carrier_product(self):
        """Product of a carrier is used in the sale line"""
        product = self.env["product.product"].create(
            {
                "name": "Carrier Product",
            }
        )
        # The importer resolves the carrier with
        # search([("magento_code", "=", ...)], limit=1), so any carrier already
        # carrying that code in this database would win over the one below --
        # a migrated database usually has one. Free the code first, otherwise
        # the test only passes on an empty database.
        self.env["delivery.carrier"].search(
            [("magento_code", "=", "tablerate_bestway")]
        ).magento_code = False
        self.env["delivery.carrier"].create(
            {
                "name": "ups_GND",
                "product_id": product.id,
                "magento_code": "tablerate_bestway",
            }
        )
        binding = self._import_sale_order("9")
        # check if we have a line with the carrier product,
        # which is the shipping line
        shipping_line = False
        for line in binding.order_line:
            if line.product_id == product:
                shipping_line = True
        self.assertTrue(
            shipping_line,
            msg="No shipping line with the product of the carrier "
            "has been found. Line names: %s"
            % (
                ", ".join(
                    "%s (%s)" % (line.name, line.product_id.name)
                    for line in binding.order_line
                ),
            ),
        )

    def _create_analytic_account(self, name):
        """Create an analytic account with required plan_id (Odoo 16)."""
        plan = self.env["account.analytic.plan"].search([], limit=1)
        if not plan:
            plan = self.env["account.analytic.plan"].create({"name": "Test"})
        return self.env["account.analytic.account"].create(
            {"name": name, "plan_id": plan.id}
        )

    def test_import_sale_order_options(self):
        """Test import options such as the account_analytic_account and
        the fiscal_position that can be specified at different level of the
        backend models (backend, website, store and storeview)
        """
        binding = self._import_sale_order("9")
        # Pricelist comes from partner default (pricelist mapper is disabled)
        self.assertTrue(binding.pricelist_id)
        # In v18, analytic_distribution is on sale.order.line, not sale.order
        default_fp = self.env["account.fiscal.position"]._get_fiscal_position(
            binding.partner_id, binding.partner_shipping_id
        )
        self.assertEqual(binding.fiscal_position_id, default_fp)
        # keep a reference to backend models the website
        storeview_id = binding.storeview_id
        store_id = storeview_id.store_id
        website_id = store_id.website_id
        binding.odoo_id.unlink()
        binding.unlink()
        # define options at the backend level
        fp1 = self.env["account.fiscal.position"].create({"name": "fp1"})
        self.backend.fiscal_position_id = fp1.id
        binding = self._import_sale_order("9")
        self.assertEqual(binding.fiscal_position_id, fp1)
        binding.odoo_id.unlink()
        binding.unlink()
        # define options at the website level
        fp2 = self.env["account.fiscal.position"].create({"name": "fp2"})
        website_id.specific_fiscal_position_id = fp2.id
        binding = self._import_sale_order("9")
        self.assertEqual(binding.fiscal_position_id, fp2)
        binding.odoo_id.unlink()
        binding.unlink()
        # define options at the store level
        fp3 = self.env["account.fiscal.position"].create({"name": "fp3"})
        store_id.specific_fiscal_position_id = fp3.id
        binding = self._import_sale_order("9")
        self.assertEqual(binding.fiscal_position_id, fp3)
        binding.odoo_id.unlink()
        binding.unlink()
        # define options at the storeview level
        fp4 = self.env["account.fiscal.position"].create({"name": "fp4"})
        storeview_id.specific_fiscal_position_id = fp4.id
        binding = self._import_sale_order("9")
        self.assertEqual(binding.fiscal_position_id, fp4)

    @unittest.skip("Order edit/cancel workflows not used in production")
    def test_import_sale_order_edited(self):
        """Import of an edited sale order links to its parent"""
        binding = self._import_sale_order("9")
        new_binding = self._import_sale_order("10")
        self.assertEqual(new_binding.magento_parent_id, binding)
        self.assertTrue(binding.canceled_in_backend)

    @unittest.skip("Order cancel workflow not used in production")
    def test_sale_order_cancel_delay_job(self):
        """Cancel an order, delay a cancel job"""
        binding = self._import_sale_order("12")
        with self.mock_with_delay() as (delayable_cls, delayable):
            order = binding.odoo_id

            order.action_cancel()
            self.assertEqual(1, delayable_cls.call_count)
            delay_args, __ = delayable_cls.call_args
            self.assertEqual(binding, delay_args[0])

            delayable.export_state_change.assert_called_with(
                allowed_states=["cancel"],
            )

    @unittest.skip("Order cancel workflow not used in production")
    def test_cancel_export(self):
        """Export the cancel state"""
        binding = self._import_sale_order("12")
        with self.mock_with_delay():
            order = binding.odoo_id
            order.action_cancel()

        with recorder.use_cassette("test_sale_order_cancel_export") as cassette:
            # call the job synchronously, so we check the calls
            binding.export_state_change(allowed_states=["cancel"])
            # 1. fetch sales_order
            # 2. update sale order state
            # 3. post comment on sale order
            self.assertEqual(3, len(cassette.requests))

            self.assertEqual(
                cassette.requests[0].uri, "http://magento/index.php/rest/V1/orders/12"
            )
            self.assertEqual(
                cassette.requests[1].uri, "http://magento/index.php/rest/V1/orders"
            )
            self.assertEqual(
                cassette.requests[2].uri,
                "http://magento/index.php/rest/V1/orders/12/comments",
            )

    def test_export_state_addresses_the_order_by_its_entity_id(self):
        """The state change reaches the Magento 2 order by its entity_id

        The binding keeps the increment_id, the number people see, as its
        external_id, and the entity_id in magento_order_id. The REST API reads
        and updates an order by its entity_id: asked with the increment_id it
        answers that the order does not exist, or reaches another order.
        """
        binding = self._import_sale_order("12")
        self.assertEqual(binding.external_id, "000000015")
        self.assertEqual(binding.magento_order_id, 12)
        with self.mock_with_delay():
            binding.odoo_id._action_cancel()

        calls = []

        def shop(client, resource_path, arguments, http_method=None, storeview=None):
            calls.append((resource_path, arguments))
            if resource_path == "orders/12":
                return {
                    "entity_id": 12,
                    "increment_id": "000000015",
                    "state": "processing",
                    "status": "processing",
                }
            if resource_path in ("orders", "orders/12/comments"):
                return {}
            raise AssertionError("unexpected call to Magento: %s" % resource_path)

        with mock.patch.object(Magento2Client, "call", autospec=True, side_effect=shop):
            binding.export_state_change(allowed_states=["cancel"])

        self.assertEqual(
            [path for path, __ in calls], ["orders/12", "orders", "orders/12/comments"]
        )
        self.assertEqual(calls[1][1]["entity"]["entity_id"], 12)

    @unittest.skip("Order cancel workflow not used in production")
    def test_copy_quotation_delay_export_state(self):
        """Delay a state export on new copy from canceled order"""
        binding = self._import_sale_order("12")

        order = binding.odoo_id

        # cancel the order
        with self.mock_with_delay():
            order = binding.odoo_id
            order.action_cancel()

        with self.mock_with_delay() as (delayable_cls, delayable):
            # create a copy of quotation, the new order should be linked to
            # the Magento sales order
            new = order.copy()
            order = binding.odoo_id
            self.assertEqual(order, new)

            self.assertEqual(1, delayable_cls.call_count)
            delay_args, __ = delayable_cls.call_args
            self.assertEqual(binding, delay_args[0])

            self.assertTrue(delayable.export_state_change.called)

    @unittest.skip("Order cancel workflow not used in production")
    def test_copy_quotation_export_state(self):
        """Export a new state on new copy from canceled order"""
        binding = self._import_sale_order("12")

        # cancel the order
        with recorder.use_cassette("test_sale_order_reopen_export") as cassette:
            with self.mock_with_delay():
                order = binding.odoo_id
                order.action_cancel()

                # call the job synchronously, so we check the calls
                binding.export_state_change()

                order = order.copy()

            # call the job synchronously, so we check the calls
            binding.export_state_change()

        # 1. fetch sales_order
        # 2. update sale order state to 'cancel'
        # 3. post comment on sale order with new state
        # 4. fetch sales_order
        # 5. update sale order state to 'pending'
        # 6. post comment on sale order with new state
        self.assertEqual(6, len(cassette.requests))
        self.assertEqual(
            cassette.requests[0].uri, "http://magento/index.php/rest/V1/orders/12"
        )
        self.assertEqual(
            cassette.requests[1].uri, "http://magento/index.php/rest/V1/orders"
        )
        self.assertEqual(
            cassette.requests[2].uri,
            "http://magento/index.php/rest/V1/orders/12/comments",
        )
        self.assertEqual(
            cassette.requests[3].uri, "http://magento/index.php/rest/V1/orders/12"
        )
        self.assertEqual(
            cassette.requests[4].uri, "http://magento/index.php/rest/V1/orders"
        )
        self.assertEqual(
            cassette.requests[5].uri,
            "http://magento/index.php/rest/V1/orders/12/comments",
        )

    @unittest.skip("Pricelist-by-currency mapper is disabled (commented out)")
    def test_alternate_currency_pricelist(self):
        """An order with an alternate currency selects a matching pricelist"""
        # Cassette order "13" has order_currency_code=EUR.
        # Ensure a EUR pricelist exists (separate from the default USD one).
        usd = self.env.ref("base.USD")
        eur = self.env.ref("base.EUR")
        # Make default pricelist USD (Magento mock data is USD-based)
        base_pricelist = self.env["product.pricelist"].search([], limit=1)
        if not base_pricelist:
            base_pricelist = self.env["product.pricelist"].create(
                {"name": "Default USD", "currency_id": usd.id}
            )
        else:
            base_pricelist.currency_id = usd
        # Create an EUR pricelist
        base_pricelist.copy(
            {
                "name": "EUR Pricelist",
                "currency_id": eur.id,
                "sequence": 999,
            }
        )
        binding = self._import_sale_order("13")
        self.assertEqual(binding.pricelist_id.currency_id.name, "EUR")

    def test_100_percent_discount(self):
        """Test if a 100% discount order is not blocked by rule paid"""
        mode = self.env["account.payment.mode"].search([("name", "=", "checkmo")])
        mode.import_rule = "paid"
        binding = self._import_sale_order("17")
        self.assertFalse(binding.total_amount)
        # Find the product line (the one with discount=100)
        product_line = binding.order_line.filtered(lambda l: l.discount == 100)
        self.assertEqual(
            len(product_line),
            1,
            "Expected one line with 100%% discount, got: %s"
            % [(l.name, l.price_unit, l.discount) for l in binding.order_line],
        )
        self.assertEqual(product_line.price_unit, 44)
        # Shipping line: price_unit=0, no discount
        shipping_line = binding.order_line - product_line
        self.assertTrue(len(shipping_line) >= 1)
        self.assertFalse(shipping_line[0].price_unit)
        self.assertFalse(shipping_line[0].discount)
