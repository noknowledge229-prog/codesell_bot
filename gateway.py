"""Razorpay client. To use another gateway, write a class with create / state / close / test."""
import aiohttp

BASE = "https://api.razorpay.com/v1"


class GatewayError(Exception):
    pass


class Razorpay:
    def __init__(self, key_id: str, secret: str):
        self.auth = aiohttp.BasicAuth(key_id, secret)

    async def _req(self, method, path, body=None):
        try:
            async with aiohttp.ClientSession(auth=self.auth, timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.request(method, BASE + path, json=body) as r:
                    data = await r.json(content_type=None)
                    if r.status >= 400:
                        raise GatewayError(data.get("error", {}).get("description", f"HTTP {r.status}"))
                    return data
        except GatewayError:
            raise
        except Exception as e:  # network, timeout, bad JSON
            raise GatewayError(f"{type(e).__name__}: {e}") from e

    async def test(self):
        await self._req("GET", "/payments?count=1")

    async def create(self, amount: int, ref: str, desc: str, close_by: int) -> dict:
        """A single-use fixed-amount UPI QR; a payment link if the account has no QR feature."""
        try:
            d = await self._req("POST", "/payments/qr_codes", {
                "type": "upi_qr", "name": ref, "usage": "single_use", "fixed_amount": True,
                "payment_amount": amount, "description": desc, "close_by": close_by})
            return {"kind": "qr", "id": d["id"], "url": d["image_url"]}
        except GatewayError:
            d = await self._req("POST", "/payment_links", {
                "amount": amount, "currency": "INR", "reference_id": ref, "description": desc,
                "expire_by": close_by})
            return {"kind": "link", "id": d["id"], "url": d["short_url"]}

    async def state(self, kind: str, gid: str, amount: int) -> str:
        """'paid', 'open' or 'dead' (can no longer be paid)."""
        if kind == "qr":
            pays = await self._req("GET", f"/payments/qr_codes/{gid}/payments")
            got = sum(p["amount"] for p in pays.get("items", []) if p.get("status") == "captured")
            if got >= amount:
                return "paid"
            qr = await self._req("GET", f"/payments/qr_codes/{gid}")
            return "dead" if qr.get("status") == "closed" else "open"
        d = await self._req("GET", f"/payment_links/{gid}")
        if d.get("status") == "paid" and d.get("amount_paid", 0) >= amount:
            return "paid"
        return "dead" if d.get("status") in ("cancelled", "expired") else "open"

    async def close(self, kind: str, gid: str):
        path = f"/payments/qr_codes/{gid}/close" if kind == "qr" else f"/payment_links/{gid}/cancel"
        await self._req("POST", path)

    async def download(self, url: str):
        """QR picture bytes, or None if the URL isn't a plain image."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.get(url) as r:
                    if r.status == 200 and r.content_type.startswith("image/"):
                        return await r.read()
        except Exception:
            pass
        return None
