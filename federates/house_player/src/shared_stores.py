"""One metadata and one timeseries connection per process, shared by its federates.

CST gives every federate its own MongoDB and PostgreSQL connection and its own copy
of the federation document. With one load player per load that is thousands of
connections and copies per run: a container of 400 players ran out of file handles,
and MongoDB reset connections at about 450.

``install`` replaces CST's two factories, as seen from ``cosim_toolbox.sims.federate``,
with ones that hand every federate in this process the same store. A store connects
for its first user and disconnects after its last; every call into it holds a lock,
because CST's managers are not written for concurrent use.
"""

import threading
from collections.abc import Callable
from typing import Any

import cosim_toolbox.sims.federate as cst_federate


class SharedStore:
    """A CST metadata or timeseries manager shared by the threads of one process."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        """Remember how to build the real manager; build it on first connect."""
        self._factory = factory
        self._inner: Any = None
        self._users = 0
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, str], Any] = {}

    def connect(self) -> bool:
        """Connect the real manager for the first user, and count every user."""
        with self._lock:
            if self._inner is None:
                inner = self._factory()
                if not inner.connect():
                    raise ConnectionError(f"{type(inner).__name__} could not connect")
                self._inner = inner
            self._users += 1
            return True

    def disconnect(self) -> None:
        """Disconnect the real manager once its last user is done."""
        with self._lock:
            self._users -= 1
            if self._users == 0 and self._inner is not None:
                self._inner.disconnect()
                self._inner = None

    def read_scenario(self, name: str) -> Any:
        """Read a scenario once per process; every federate gets the same dict."""
        return self._cached("scenario", name)

    def read_federation(self, name: str) -> Any:
        """Read the federation once per process, not once per federate.

        Federates only read it, so one copy serves them all.
        """
        return self._cached("federation", name)

    def _cached(self, kind: str, name: str) -> Any:
        with self._lock:
            if (kind, name) not in self._cache:
                self._cache[(kind, name)] = getattr(self._inner, f"read_{kind}")(name)
            return self._cache[(kind, name)]

    def __getattr__(self, name: str) -> Any:
        """Forward everything else to the real manager, one caller at a time."""
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def locked(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                return getattr(self._inner, name)(*args, **kwargs)

        return locked


def install() -> None:
    """Make every CST federate created after this share this process's stores."""
    stores: dict[tuple, SharedStore] = {}
    lock = threading.Lock()
    make_metadata = cst_federate.create_metadata_manager
    make_timeseries = cst_federate.create_timeseries_manager

    def shared(key: tuple, factory: Callable[[], Any]) -> SharedStore:
        with lock:
            if key not in stores:
                stores[key] = SharedStore(factory)
            return stores[key]

    def metadata(backend: str = "mongo", **kwargs: Any) -> SharedStore:
        return shared(("meta", backend), lambda: make_metadata(backend, **kwargs))

    def timeseries(backend: str, analysis_name: str, **kwargs: Any) -> SharedStore:
        return shared(
            ("data", backend, analysis_name),
            lambda: make_timeseries(backend, analysis_name, **kwargs),
        )

    cst_federate.create_metadata_manager = metadata
    cst_federate.create_timeseries_manager = timeseries
