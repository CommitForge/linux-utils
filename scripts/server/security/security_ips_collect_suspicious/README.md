# Review error-response client IPs

Collects numeric client addresses from standard Apache common/combined access logs. **4xx/5xx responses are review candidates, not proof of an attack.** The script never blocks addresses or changes firewall rules.

Requires Bash and Python 3 (standard library only). Preview is the default and creates no files:

```bash
bash security_ips_collect_suspicious.sh --log ./access.log --output ./addresses.txt --json
```

Save deliberately with `--apply`. The output directory must already exist, belong to the invoking user and have no group/world write permission. Run with only the permissions needed to read the log and write that directory; root is not inherently required.

```bash
bash security_ips_collect_suspicious.sh --log ./access.log --output ./addresses.txt --apply
```

`--whitelist FILE` and repeatable `--blocked FILE` accept IPv4, IPv6 and CIDR entries, one per line; blank lines and `#` comments are allowed. Exclusions apply to both existing and newly collected addresses. Existing addresses are merged, normalized, sorted and deduplicated. Limits are configurable with `--max-lines` and `--max-addresses`.

The previous automatic UFW/iptables/firewalld parsing has been removed. Port-specific or conditional firewall rules cannot safely be treated as an address blocked for all traffic; firewalld also has no `--list-blacklist` command. Supply a reviewed address/CIDR list explicitly when exclusion is appropriate. Installed firewall tools are never invoked.

Malformed records, invalid IP lists, changing inputs, scan limits, symlinks, special files and concurrent writers cause an error rather than saving a partial collection. For a busy log, use a stable log snapshot. Output cannot overwrite the log or exclusion lists. An apply uses a persistent lock file plus a private temporary file, fsync and atomic replacement; output mode is `0600`.

Exit **0** means complete preview/save; **2** means usage or processing failure. Keep logs, IP lists and generated JSON private and outside the source repository. No collection is sent anywhere.
