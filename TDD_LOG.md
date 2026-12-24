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

The final verified suite result was `34 passed, 1 skipped, 1 warning`. The in-suite skip is only because `shellcheck` is not installed in the project environment; an external ephemeral `shellcheck-py` run passed both rendered scripts. The warning is from an upstream dependency. Python compilation, rendered/template Bash syntax, JSON parsing, the installed console command, and a real dummy noninteractive setup probe also passed.
