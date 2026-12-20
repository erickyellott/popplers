"""The same ping endpoint in each framework, for compare.py and load.py.

    GET /ping -> 200 "pong\\n", text/plain

Each is written the way the framework's docs recommend, with defaults that
would skew a benchmark (debug mode, middleware) turned off.

Run directly to serve Tornado, which isn't ASGI:

    python bench/apps.py tornado 8005
"""

import sys

import django
import django.conf
import django.core.asgi
import django.http
import django.urls
import fastapi
import fastapi.responses
import starlette.applications
import starlette.responses
import starlette.routing
import tornado.ioloop
import tornado.web

import popplers


# popplers

class PopplersPingHandler(popplers.Handler):
    async def get(self, request):
        return popplers.Response("pong\n")


popplers_router = popplers.Router(routes=[("/ping", "GET", PopplersPingHandler)])
popplers_app = popplers.App(router=popplers_router)


# Starlette

async def starlette_ping(request):
    return starlette.responses.PlainTextResponse("pong\n")


starlette_app = starlette.applications.Starlette(routes=[
    starlette.routing.Route("/ping", starlette_ping),
])


# FastAPI

fastapi_app = fastapi.FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@fastapi_app.get("/ping", response_class=fastapi.responses.PlainTextResponse)
async def fastapi_ping():
    return "pong\n"


# Django

django.conf.settings.configure(
    DEBUG=False,
    SECRET_KEY="bench",
    ALLOWED_HOSTS=["*"],
    ROOT_URLCONF=__name__,
    MIDDLEWARE=[],
    INSTALLED_APPS=[],
)


async def django_ping(request):
    return django.http.HttpResponse("pong\n", content_type="text/plain; charset=utf-8")


urlpatterns = [
    django.urls.path("ping", django_ping),
]

django_app = django.core.asgi.get_asgi_application()


# Tornado (not ASGI: serve it with `python bench/apps.py tornado PORT`)

class TornadoPingHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_header("content-type", "text/plain; charset=utf-8")
        self.write("pong\n")


def serve_tornado(port):
    app = tornado.web.Application([(r"/ping", TornadoPingHandler)])
    app.listen(port, address="127.0.0.1")
    tornado.ioloop.IOLoop.current().start()


if __name__ == "__main__":
    if sys.argv[1:2] == ["tornado"]:
        serve_tornado(int(sys.argv[2]))
