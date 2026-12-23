from shared.shipping import shipping_cents


def test_shipping_is_free_from_50():
    assert [shipping_cents(cents) for cents in (4999, 5000)] == [490, 0]
