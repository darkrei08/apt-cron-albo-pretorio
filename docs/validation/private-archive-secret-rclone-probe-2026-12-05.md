# Private archive secret and rclone probe (2026-12-05)

## Result

The operator-side archive can use Infisical for runtime secret injection, but the
procedure is **not yet stable**. The design is ready for implementation only as a
single-writer, versioned-object protocol with explicit conflict failure. It must not
claim atomic remote creation, WORM storage or overwrite protection from rclone.

No credentials were configured, no Infisical login was performed, and no Dropbox or
Google Drive transfer was attempted.

## Official sources checked

- Infisical platform repository: <https://github.com/Infisical/infisical>
- Infisical CLI repository: <https://github.com/Infisical/cli>
- Infisical CLI `run`: <https://infisical.com/docs/cli/commands/run>
- Infisical Universal Auth: <https://infisical.com/docs/documentation/platform/identities/universal-auth>
- rclone environment variables: <https://rclone.org/docs/#environment-variables>
- rclone `rcat`: <https://rclone.org/commands/rclone_rcat/>
- rclone `copy`: <https://rclone.org/commands/rclone_copy/>
- rclone `check`: <https://rclone.org/commands/rclone_check/>

The GitHub repositories are active, public, and use `main` as their default branch.

## Findings that change the design

### Infisical

`infisical run` injects selected project/environment/path secrets into the child
process. The implementation contract is therefore:

```text
infisical run --projectId=<project> --env=<environment> --path=<path> -- <archive-command>
```

Universal Auth uses a machine identity with a client ID and client secret. The
identity must be scoped to the archive project/environment/path and its token
lifetime and trusted-IP policy must be chosen by the operator. The client secret
must remain on the protected operator host; it is not a repository setting.

The archive must never call `infisical secrets export` to create a temporary
`rclone.conf` file. The preferred mode is environment-only injection of the
`RCLONE_CONFIG_<REMOTE>_<OPTION>` variables. A local config-file mode may exist as
an explicit alternative for operators who already have a protected config file.

### rclone

- `RCLONE_CONFIG` selects a config file path; remote options can also be supplied
  through `RCLONE_CONFIG_<REMOTE>_<OPTION>` environment variables.
- `rclone rcat` reads stdin but **overwrites an existing remote file**. It is not a
  create-only primitive and does not provide a lock.
- `rclone copy`/`copyto` also do not provide the required atomic no-overwrite
  transaction by themselves.
- `rclone check` is useful for post-write verification, but backend hash support is
  not universal. The fallback is a download-to-memory digest comparison.
- `--immutable`, where supported by the selected command, is only a best-effort
  mismatch guard. It is not a cross-client lock and is not a WORM guarantee.

## Stability contract for implementation

1. Select exactly one secret source: `infisical-env` or an explicit protected
   `rclone-config` file. Missing or ambiguous source fails closed.
2. Require the Infisical project ID, environment and secret path as non-secret
   configuration. Do not store tokens, client secrets or rclone config in the
   registry repository.
3. Protect the remote namespace with a local single-writer lock. Treat an
   external writer as unsupported and document that limitation.
4. Write each content version below a digest-derived directory. Never use a
   stable filename as the upload target for content bytes.
5. Upload bytes with `rclone rcat` only to a new digest-derived path. A repeated
   identical upload is idempotent because it has the same bytes and manifest
   digest; a different digest gets a different path.
6. Write the completion marker only after every file has uploaded and verified.
   The marker contains the manifest digest, file list, sizes and SHA-256 values.
7. On any pre-existing object with a different digest or an inventory/access
   failure, stop that destination and record `conflict` or `access-error`; never
   overwrite or interpret an incomplete listing as absence.
8. Verify with `rclone check` when hashes are available. Otherwise stream each
   remote object back and compare size plus SHA-256 without writing the object to
   disk.
9. Commit registry state through the existing GitHub optimistic-concurrency
   protocol only after the destination result is known. A stale registry commit is
   retried; a remote conflict is not retried blindly.
10. Keep dry-run and verify-only modes side-effect free. No Telegram call belongs
    to this path.

## Explicit non-goals

- No automatic provisioning of Infisical, Dropbox, Google Drive or rclone.
- No credentials in GitHub Actions, `registry.json`, logs, issue comments or test
  fixtures.
- No claim of atomic create, cross-client locking, WORM retention or legal archive
  immutability.

## Gate

The design can move from research to implementation when the repository adds the
single-writer/versioned-object protocol, its negative tests, and isolated provider
integration tests using operator-supplied credentials. It must remain Proposed
until those checks pass.
