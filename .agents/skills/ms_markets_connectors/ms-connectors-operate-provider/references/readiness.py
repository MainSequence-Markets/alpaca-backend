"""Check a read-only FastAPI surface and gate a worker before writing."""

from unittest.mock import Mock

from ms_markets_connectors.contracts.account_sync import ACCOUNT_SYNC_PATH, OPERATION_PATH
from ms_markets_connectors.testing.reader import assert_reader_surface


def run_worker(uid, *, schema_ready, load_authorized, capture):
    if not schema_ready():
        raise RuntimeError("Storage unavailable or incompatible")
    config = load_authorized(uid)
    if not config or config.paused:
        return None
    return capture(config)


if __name__ == "__main__":
    app = Mock()
    app.openapi.return_value = {
        "paths": {
            "/v1/project-state/capabilities": {"get": {}},
            ACCOUNT_SYNC_PATH: {"post": {}},
            OPERATION_PATH: {"get": {}},
        }
    }
    assert_reader_surface(app)
    app.openapi.return_value["paths"]["/orders"] = {"post": {}}
    try:
        assert_reader_surface(app)
    except AssertionError:
        pass
    else:
        raise AssertionError("Unexpected order route")
    reader, capture = Mock(), Mock()
    try:
        run_worker("one", schema_ready=lambda: False, load_authorized=reader, capture=capture)
    except RuntimeError:
        pass
    else:
        raise AssertionError("Worker wrote behind schema")
    reader.assert_not_called()
    reader.return_value.paused = True
    run_worker("one", schema_ready=lambda: True, load_authorized=reader, capture=capture)
    capture.assert_not_called()
    reader.return_value.paused = False
    run_worker("one", schema_ready=lambda: True, load_authorized=reader, capture=capture)
    capture.assert_called_once_with(reader.return_value)
