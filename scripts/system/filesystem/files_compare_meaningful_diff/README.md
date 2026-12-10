# Compare folder content

```bash
bash files_compare_meaningful_diff.sh ./source-a ./source-b
```

Uses GNU `diff` directly, preserving its filename quoting, directory/type checks and error reporting. Regular files compare by content; symbolic links compare by their target text without following the link. Empty directories are included. File metadata (permissions, owners and timestamps) is not compared.

Exit codes: **0** equal, **1** differences, **2** invalid input or an incomplete comparison. Output uses native `Files … differ`, `Only in …` and type/link messages; it is intended for people, not a machine protocol. A dashboard should show the exit status and bounded output together.
