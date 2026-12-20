from __future__ import annotations

from jp_deal_finder.models import ItemLinks

ONEMALL_HOME = "https://onemall.jp"
SHOP_ITEM_TYPES = frozenset({"ITEM_TYPE_BEYOND", "SHOP", "MERCARI_SHOPS"})


def build_links(item_id: str, item_type: str = "ITEM_TYPE_MERCARI") -> ItemLinks:
    """Build outbound Mercari JP, Buyee, and OneMall URLs for a listing."""
    normalized_type = (item_type or "ITEM_TYPE_MERCARI").upper()
    is_shop = normalized_type in SHOP_ITEM_TYPES or "BEYOND" in normalized_type or "SHOP" in normalized_type

    if is_shop:
        return ItemLinks(
            mercari=f"https://jp.mercari.com/shops/product/{item_id}",
            buyee=None,
            onemall=ONEMALL_HOME,
        )

    return ItemLinks(
        mercari=f"https://jp.mercari.com/item/{item_id}",
        buyee=f"https://buyee.jp/mercari/item/{item_id}",
        onemall=ONEMALL_HOME,
    )
