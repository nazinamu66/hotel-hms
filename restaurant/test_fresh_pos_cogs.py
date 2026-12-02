from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase


class FreshPOSCOGSTests(SimpleTestCase):
    def make_order(self, *, precooked_quantity, fresh_quantity):
        product = SimpleNamespace(
            product_type="FOOD",
            name="Golden Yam",
            is_stock_item=lambda: True,
        )
        item = SimpleNamespace(
            pk=1,
            menu_item=SimpleNamespace(product=product),
            quantity=precooked_quantity + fresh_quantity,
            precooked_quantity=precooked_quantity,
            fresh_quantity=fresh_quantity,
            cost_at_sale=Decimal("125.00"),
        )
        hotel = SimpleNamespace(pk=9)
        order = SimpleNamespace(
            id=71,
            department=SimpleNamespace(hotel=hotel),
            created_by=SimpleNamespace(pk=3),
            is_complimentary_breakfast=False,
            is_cogs_posted=True,
            items=SimpleNamespace(
                select_related=lambda *args, **kwargs: [item],
            ),
            save=lambda **kwargs: None,
        )
        return order

    @patch("accounting.services.postings.cogs.record_transaction")
    def test_charge_time_food_cogs_uses_only_precooked_quantity(self, record):
        from accounting.services.postings.cogs import post_cogs_for_order

        order = self.make_order(precooked_quantity=2, fresh_quantity=3)
        result = post_cogs_for_order(order)

        self.assertEqual(result["food_cogs"], Decimal("250.00"))
        record.assert_called_once()
        self.assertEqual(record.call_args.kwargs["credit_system_key"], "finished_goods_inventory")
        self.assertEqual(record.call_args.kwargs["amount"], Decimal("250.00"))

    @patch("accounting.services.postings.cogs.record_transaction")
    def test_fresh_only_food_does_not_post_finished_goods_cogs_at_pos_charge(self, record):
        from accounting.services.postings.cogs import post_cogs_for_order

        order = self.make_order(precooked_quantity=0, fresh_quantity=3)
        result = post_cogs_for_order(order)

        self.assertEqual(result["food_cogs"], Decimal("0.00"))
        record.assert_not_called()

    @patch("accounting.services.postings.cogs_reversal.record_transaction")
    def test_refund_reverses_only_precooked_food_cost(self, record):
        from accounting.services.postings.cogs_reversal import reverse_cogs_for_order

        order = self.make_order(precooked_quantity=2, fresh_quantity=3)
        result = reverse_cogs_for_order(order)

        self.assertEqual(result["food_cogs"], Decimal("250.00"))
        record.assert_called_once()
        self.assertEqual(record.call_args.kwargs["debit_system_key"], "finished_goods_inventory")
        self.assertEqual(record.call_args.kwargs["amount"], Decimal("250.00"))

    @patch("accounting.services.postings.cogs_reversal.record_transaction")
    def test_prepared_waste_outcome_keeps_precooked_food_cogs_posted(self, record):
        from accounting.services.postings.cogs_reversal import reverse_cogs_for_order

        order = self.make_order(precooked_quantity=2, fresh_quantity=3)
        result = reverse_cogs_for_order(order, include_food=False)

        self.assertEqual(result["food_cogs"], Decimal("0.00"))
        record.assert_not_called()
