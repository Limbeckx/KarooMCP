# TDD execution record

Each production behavior was added only after its corresponding test was written and observed failing.

| Slice | RED observed | GREEN observed |
|---|---|---|
| OAuth URL/state and private token store | `tests/test_oauth.py`: import failed because `auth` did not exist | 2 passed |
| Structured schema and escaped ZWO | `tests/test_workouts.py`: import failed because `workouts` did not exist | 2 passed |
| Mock OAuth exchange/refresh plus API lifecycle | `tests/test_integration.py`: import failed because `api` did not exist | 1 passed |
| Confirmation, idempotency, routes, MCP registration | `tests/test_server.py`: import failed because `server` did not exist | 3 passed |
| Successful callback caching protection | callback integration test failed because `Cache-Control` was absent | focused test passed; server suite 4 passed |
| MCP bearer authentication | unauthenticated `/mcp` returned 400 instead of the required 401 | focused test passed; final application suite 10 passed |
| DevScripts packaging renderer and Alpine/OpenRC artifacts | `tests/test_community_scripts.py`: 10 failed because `community-scripts/package.py` and README did not exist; shellcheck test skipped because shellcheck is not installed | packaging suite 11 passed, 1 skipped |
| Community Scripts naming, codeload archives, update rollback, and secret metadata | focused tests failed on all four missing behaviors; the secret-metadata test then failed on the missing `secret` flag | focused tests passed; external ShellCheck 0.12.0 passed |
| Required DevScripts testing issue | packaging test failed because `--test-url` was not implemented | focused tests passed with strict DevScripts issue URL validation |
| Setup IP detection and failure reporting | `tests/test_setup.py` collection failed because `hammerhead_karoo_mcp.setup` did not exist | focused detector tests passed |
| Private atomic env and API-key preservation | setup tests failed because `write_environment` did not exist | quoting, newline/NUL rejection, mode, cleanup, and preservation tests passed |
| Interactive/noninteractive setup CLI | setup tests failed because `run_setup` did not exist; console-entry test then failed on the missing script | prompt/getpass, no-secret-output, env, flags, and console-command tests passed |
| Community interactive setup/OpenRC DHCP refresh | revised packaging suite had 7 failures for old app vars/manual env generation and missing reconfigure/OpenRC behavior | packaging suite 12 passed, 1 environment-dependent skip |
| IP fallback without a default route | focused fallback test raised `SetupError` | focused detector test and setup suite passed |
| Relocatable native and Docker runtimes | runtime probes reproduced `ModuleNotFoundError` and console-script interpreter failures after directory relocation | non-editable installs, final-path native sync, and Docker `/venv` layout passed import/console/HTTP smoke tests |
| Native updater recovery | updater tests failed for staging-path sync, missing rollback, ignored ownership failure, ERR-trap cleanup bypass, and stale-backup deletion | 11 focused scenarios passed for download, move, sync, ownership, service, health, config-backup, stale-backup preservation, and cleanup failures |
| Service-account interpreter and file ownership | target inspection found managed Python under root-only `/root` and service-writable root-consumed files | shared `/opt/hammerhead-karoo-mcp-python`, root-owned read-only code/interpreter, root-owned `0600` config, and service-writable data only |

At [`76e4d29`](https://github.com/Limbeckx/KarooMCP/commit/76e4d2916fb56a12e6d3afaf528c991bbce69b56fbca4127c1a3fa18f9ae8b97), the combined local Python 3.12 suite passed 100 tests with Docker unavailable for one test. [GitHub CI](https://github.com/Limbeckx/KarooMCP/actions/runs/51611342973) passed on that revision, including the Alpine Docker build and startup check.

Default-path installation, reboot, update and forced rollback were tested on a disposable unprivileged Alpine/OpenRC Proxmox LXC at `42e0309`. That historical test did not cover later code, alternate configurations, physical ARM64, or live Hammerhead OAuth/workout mutations. Track those checks in [#17](https://github.com/Limbeckx/KarooMCP/issues/17).
