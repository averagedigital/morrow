import hmac
import ssl
from ipaddress import ip_address, ip_network

from aiogram.types import Update
from aiohttp import web
from pydantic import ValidationError

# Published delivery networks: https://core.telegram.org/bots/webhooks
TELEGRAM_NETWORKS = (ip_network("149.154.160.0/20"), ip_network("91.108.4.0/22"))


def webhook_app(service, secret, *, networks=TELEGRAM_NETWORKS):
    expected = secret.encode()

    async def receive(request):
        peer = request.transport.get_extra_info("peername") if request.transport else None
        if not peer or not any(ip_address(peer[0]) in network for network in networks):
            raise web.HTTPForbidden()
        tokens = request.headers.getall("X-Telegram-Bot-Api-Secret-Token", [])
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), expected):
            raise web.HTTPForbidden()
        try:
            update = Update.model_validate_json(await request.read())
        except ValidationError:
            raise web.HTTPBadRequest() from None
        service.accept(update.model_dump(mode="json", by_alias=True, exclude_none=True))
        return web.Response(status=200)

    app = web.Application(client_max_size=1024 * 1024)
    app.router.add_post("/telegram", receive)
    return app


async def listen(service, stop):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain("/run/morrow-tls/cert.pem", "/run/morrow-tls/key.pem")
    app = webhook_app(service, service.cfg.telegram_webhook_secret.get_secret_value())
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", 8443, ssl_context=tls).start()
        await stop.wait()
    finally:
        await runner.cleanup()
