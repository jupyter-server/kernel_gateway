# Copyright (c) Jupyter Development Team.
# Distributed under the terms of the Modified BSD License.
"""Tornado handlers for session CRUD."""

import asyncio
import json

import jupyter_server.services.sessions.handlers as server_handlers
import tornado
from jupyter_core.utils import ensure_async
from jupyter_server.auth.decorator import authorized
from jupyter_client.jsonutil import json_default

from ...mixins import CORSMixin, JSONErrorsMixin, TokenAuthorizationMixin


class SessionRootHandler(
    TokenAuthorizationMixin, CORSMixin, JSONErrorsMixin, server_handlers.SessionRootHandler
):
    """Extends the notebook root session handler with token auth, CORS, and
    JSON errors.
    """

    async def get(self):
        """Overrides the super class method to honor the kernel listing
        configuration setting.

        Raises
        ------
        tornado.web.HTTPError
            If kg_list_kernels is False, respond with 403 Forbidden
        """
        if "kg_list_kernels" not in self.settings or self.settings["kg_list_kernels"] is not True:
            raise tornado.web.HTTPError(403, "Forbidden")
        else:
            await super().get()


class SessionHandler(
    TokenAuthorizationMixin, CORSMixin, JSONErrorsMixin, server_handlers.SessionHandler
):
    """Extends the session handler to support Kernel Gateway's synchronous SessionManager."""

    @tornado.web.authenticated
    @authorized
    async def get(self, session_id):
        """Get the JSON model for a single session."""
        model = await ensure_async(self.session_manager.get_session(session_id=session_id))
        self.finish(json.dumps(model, default=json_default))

    @tornado.web.authenticated
    @authorized
    async def patch(self, session_id):
        """Patch updates sessions for path, name, type, and kernel."""
        sm = self.session_manager
        km = self.kernel_manager
        model = self.get_json_body()
        if model is None:
            raise tornado.web.HTTPError(400, "No JSON data provided")

        before = await ensure_async(sm.get_session(session_id=session_id))

        changes = {}
        if "notebook" in model and "path" in model["notebook"]:
            self.log.warning("Sessions API changed, see updated swagger docs")
            model["path"] = model["notebook"]["path"]
            model["type"] = "notebook"
        if "path" in model:
            changes["path"] = model["path"]
        if "name" in model:
            changes["name"] = model["name"]
        if "type" in model:
            changes["type"] = model["type"]
        if "kernel" in model:
            if model["kernel"].get("id") is not None:
                kernel_id = model["kernel"]["id"]
                if kernel_id not in km:
                    raise tornado.web.HTTPError(400, "No such kernel: %s" % kernel_id)
                changes["kernel_id"] = kernel_id
            elif model["kernel"].get("name") is not None:
                kernel_name = model["kernel"]["name"]
                try:
                    kernel_id = await ensure_async(
                        km.start_kernel(
                            path=changes.get(
                                "path",
                                before.get("path") or (before.get("notebook") or {}).get("path"),
                            ),
                            kernel_name=kernel_name,
                        )
                    )
                    changes["kernel_id"] = kernel_id
                except Exception as e:
                    msg = "The '%s' kernel could not be started: %s" % (kernel_name, repr(str(e)))
                    status_msg = "Error starting kernel %s" % kernel_name
                    self.log.error("Error starting kernel: %s", kernel_name)
                    self.set_status(501)
                    self.finish(json.dumps({"message": msg, "short_message": status_msg}))
                    return

        await ensure_async(sm.update_session(session_id, **changes))
        s_model = await ensure_async(sm.get_session(session_id=session_id))

        if s_model["kernel"]["id"] != before["kernel"]["id"]:
            fut = asyncio.ensure_future(ensure_async(km.shutdown_kernel(before["kernel"]["id"])))
            if not getattr(km, "use_pending_kernels", None):
                await fut
        self.finish(json.dumps(s_model, default=json_default))


default_handlers = []
for path, cls in server_handlers.default_handlers:
    if cls.__name__ in globals():
        # Use the same named class from here if it exists
        default_handlers.append((path, globals()[cls.__name__]))
    else:
        # Everything should have CORS and token auth
        bases = (TokenAuthorizationMixin, CORSMixin, cls)
        default_handlers.append((path, type(cls.__name__, bases, {})))
