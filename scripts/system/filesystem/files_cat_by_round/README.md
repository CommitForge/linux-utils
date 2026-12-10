# Read files in rounds

```bash
bash files_cat_by_round.sh ./myfolder 2 12
```

Prints round 2 with 12 files per round (default: 12). Regular files in the chosen folder are sorted in byte order; subfolders and symbolic links are excluded. Filenames containing spaces, newlines or leading dashes are supported. Titles quote filenames; file contents are printed verbatim.

Round numbers and page sizes are positive decimal integers up to 999999999. Leading zeros are accepted. An unreadable file is reported while the remaining files in the round are still attempted.

Exit **0** means the whole round was read; **1** means invalid input, an empty/unreadable folder, an out-of-range round or a read failure. The command only reads source files.
