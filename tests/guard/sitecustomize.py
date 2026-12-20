import os
if os.environ.get("FXGUARD_LOG"):
    import fxguard
    fxguard.install()
