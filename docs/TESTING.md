# Running the tests

    tools/test-isolated.sh                      # the whole suite: read-only system, no network, writes only in a fresh temp folder
    tools/test-isolated.sh -q tests/test_x.py

Needs bubblewrap (`bwrap`). A test that writes outside its temp folder, opens a network connection or calls a model fails, also when a child
process or an external program does it (`tests/guard/fxguard.py` for Python, the sandbox for everything else). Model calls are off
(`FLUXPLACE_AI=0`); a test of that code uses a fake command.

The suite uses synthetic fixtures only. Tests on a project's own files are in `tests/project` and run only with a manifest that stays outside this
repository:

    FLUXPLACE_PROJECT_TESTS=/path/manifest.toml tools/test-isolated.sh -q tests/project
