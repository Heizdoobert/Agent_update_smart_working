# Runtime Truth Progress

Evidence log for the Generator, one section per slice. Verdicts belong to the Evaluator and the user.

## Slice 0 mutation proof

Throwaway copy of the Slice 0 tree (`tar` copy outside the worktree, `.venv` symlinked). One golden byte flipped in `tests/golden/mcp_responses.json`: the `ping` response `"id": 2` becomes `"id": 9`. Command: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<tmp> .venv/bin/python -m pytest tests/test_mcp_golden.py -q -p no:cacheprovider`. Result: rc=1, test fails.

Failing output (tail):

```
        assert list(actual) == list(expected)
        for name in expected:
>           assert actual[name] == expected[name], f"golden mismatch: {name}"
E           AssertionError: golden mismatch: ping
E           assert '{"jsonrpc": ..."result": {}}' == '{"jsonrpc": ..."result": {}}'
E             
E             - {"jsonrpc": "2.0", "id": 9, "result": {}}
E             ?                          ^
E             + {"jsonrpc": "2.0", "id": 2, "result": {}}
E             ?                          ^

tests/test_mcp_golden.py:88: AssertionError
=========================== short test summary info ============================
FAILED tests/test_mcp_golden.py::test_mcp_responses_match_golden - AssertionE...
1 failed in 0.47s
```

The real tree was not edited for this proof.
