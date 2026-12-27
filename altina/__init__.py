"""Altina's plugin for Hermes: connects the worker and the /altina command to the Hermes it's installed in."""

import contextvars
import os
import re
import socket
import threading

from hermes_sdk import Plugin

from .hermes import Hermes
from .pairing import Pairing, where_name
from .show import short_lines
from .store import Store
from .worker import Worker

plugin = Plugin()
_pairings = {}  # one per profile this process serves, by its data folder

NOT_HERE = ("For your safety, /altina works only when you type it yourself in a private chat with your Hermes: "
            "not in a group, a channel, a scheduled job or a script.")


@plugin.setup
def setup(ctx):
    services = ctx.services
    hermes = Hermes(lambda: services.secrets.get("API_SERVER_KEY"))
    folder = str(services.data_dir)
    pairing = _pairings[folder] = Pairing(Store(folder), hermes, lambda: _where(services))

    def end_pairing():
        _pairings.pop(folder, None)
        pairing.stop()

    ctx.on_cleanup(end_pairing)
    # Hermes loads plugins in other processes too. Tasks are taken only in the gateway. The worker asks for
    # the role itself, because a gateway that's still starting can load the plugin while its role is "cli".
    worker = Worker(Store(folder), hermes)
    # A daemon thread, so a long poll never holds up Hermes's own exit. It keeps the caller's
    # context because Hermes finds the profile's settings through it.
    run = contextvars.copy_context().run
    threading.Thread(target=run, args=(worker.run, lambda: services.process_role == "gateway"),
                     name="altina", daemon=True).start()
    ctx.on_cleanup(worker.stop)


@plugin.command("altina", "Connect this Hermes to the Altina app", args_hint="CODE", busy_policy="dispatch")
def altina(ctx, raw_args):
    return _answer(ctx, raw_args)


@plugin.command("altina-disconnect", "Disconnect this Hermes from Altina", busy_policy="dispatch")
def altina_disconnect(ctx, raw_args):
    return _answer(ctx, "disconnect")


def _answer(ctx, text):
    return short_lines(_said(ctx, text))


def _said(ctx, text):
    pairing = _pairings.get(str(ctx.services.data_dir))
    if pairing is None:
        return "Altina's plugin is still starting. Try again in a moment."
    if not _typed_in_private(ctx.session):
        return NOT_HERE
    return pairing.command(text, (ctx.platform, ctx.session_key or ctx.session_id))


# Messengers where a private chat has one person at the other end, who proved to be them. Not email, SMS, IRC or ntfy: there a
# stranger can write as someone else, or read along.
PRIVATE = {"telegram", "discord", "slack", "whatsapp", "whatsapp_cloud", "signal", "matrix", "mattermost", "teams", "google_chat",
           "bluebubbles", "imessage", "simplex", "line", "feishu", "weixin", "wecom", "qqbot", "dingtalk"}


def _typed_in_private(session):
    """Hermes runs slash commands only for people it lets in, never from what the model writes. This also
    leaves out group chats, and sessions that Hermes itself says no person is typing in."""
    if session.origin is not None and (session.chat_type != "dm" or session.platform not in PRIVATE):
        return False
    if session.platform in ("webhook", "msgraph_webhook", "api_server", "kanban", "tool"):
        return False
    return session.cron is None and session.source not in ("tool", "oneshot", "cron")


def _named(profile):
    """What Hermes itself calls this agent: its title (under ui_meta, hermes-bots), then its display name, as Hermes's app does."""
    bots = re.search(r"^([ \t]+)hermes-bots:[ \t]*\n((?:\1[ \t]+.*\n?|[ \t]*\n)+)", profile, re.M)
    title = bots and re.search(r"^[ \t]+title:[ \t]*(.+)$", bots[2], re.M)
    display = re.search(r"^display_name:[ \t]*(.+)$", profile, re.M)
    names = (found[1].strip("\"' ") for found in (title, display) if found)
    return next((name for name in names if name and name not in ("null", "~")), None)


def _where(services):
    try:
        profile = (services.profile_home / "profile.yaml").read_text()
    except (OSError, ValueError):
        profile = ""
    return where_name(services.profile, _named(profile),
                      os.environ.get("HERMES_DASHBOARD_PUBLIC_URL"), socket.gethostname())
