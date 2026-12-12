SERVICE_FIND_TIMEOUT_S = 2.5


class EcuOfflineError(RuntimeError):
    """The ECU was not found in time, so the command was never sent."""
