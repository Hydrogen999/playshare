import asyncio

from app.routers import pay_return as p


def test_confirms_without_login(monkeypatch):
    seen = []

    async def fake(db, ref):
        seen.append(ref)
        return {"ok": True}

    monkeypatch.setattr(p, "confirm", fake)
    page = lambda **k: asyncio.run(p.pay_return(db=None, **k)).body.decode()
    assert "Payment successful" in page(tx_ref="flw_abc123", status="successful")
    assert "not confirmed" in page(tx_ref="flw_abc123", status="cancelled")
    assert "not confirmed" in page(tx_ref="<script>")
    assert seen == ["flw_abc123"]
