"""Memory: blueprint, model, page, and sidebar entry."""

from nosy.memory.views import bp_memory


def init_app(app):
    app.register_blueprint(bp_memory)
    app.navigation.append(
        {
            "title": "Memories",
            "icon": "ti ti-brain",
            "to": "/memories/",
        }
    )
