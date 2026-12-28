"""The provider's lists of models. A run asks for one when it needs to place a saved or wired setting, tell what
files a model takes, split a long text or recording, or ask for a job, and no catalog was given that has the model
(planned_settings.lacks_list, saved_settings.needs_entry).
"""

import threading
import time

from .engine import NodeCancelled, user_agent
from .fields import strict_json
from .steps import as_dict
from .transport import send, within_origin

_PATHS = {"image": "/api/v1/image-models", "video": "/api/v1/video-models", "audio": "/api/v1/audio-models",
          "model3d": "/api/v1/3d-models"}
LIST_TIMEOUT_S = 30.0
# How often the caller's cancel object is looked at meanwhile.
_CANCEL_POLL_S = 0.05


def _load(engine, kind):
    """The models of one kind, none when the list does not come. It is public, so the key stays at home."""
    url, headers = engine.base_url + _PATHS[kind], {"User-Agent": user_agent()}
    late = NodeCancelled("the list of models did not come in time", code="network")
    try:
        with engine.step_limit(time.monotonic() + LIST_TIMEOUT_S, late):
            resp = engine._read(url, lambda timeout: send(engine.http, "GET", url, headers, None, timeout,
                                                          may_follow=within_origin), True)
        answer = strict_json(resp.text()) if 200 <= resp.status < 300 else None
    except Exception:       # a transport of the caller can fail in any way
        return []
    rows = answer if isinstance(answer, list) else as_dict(answer).get("data")
    return rows if isinstance(rows, list) else []


def with_model_lists(engine, catalog, kinds, cancel=None):
    """The catalog with these lists behind the rows that were given. One that does not come adds nothing. It ends
    early when the run does: at the deadline of ``engine``, or once ``cancel`` is set, which cancels the engine."""
    catalog, lists = dict(catalog or {}), {}

    def load(kind):
        lists[kind] = _load(engine, kind)
    threads = [threading.Thread(target=load, args=(kind,), daemon=True) for kind in kinds]
    for thread in threads:
        thread.start()
    for thread in threads:
        while thread.is_alive() and not engine.cancelled():
            thread.join(_CANCEL_POLL_S)
            if cancel is not None and cancel.is_set():
                engine.cancel()
    for kind in kinds:
        given = catalog.get(kind)
        catalog[kind] = [*(given if isinstance(given, list) else ()), *lists.get(kind, ())]
    return catalog
