from .router import BloodRouter


def register(ctx):
    ctx.register_web_search_provider(BloodRouter())
