# Security

## Reporting a vulnerability

Please report vulnerabilities **privately**, not in a public issue: on GitHub, open the repository's **Security** tab and choose **Report a vulnerability** ([direct link](https://github.com/satyanpadhy/PhoneSimul/security/advisories/new)). Only the maintainers see the report. Include the version (`phonesimul version`), the configuration involved (with secrets removed), and steps to reproduce. You should get an acknowledgement within a few working days and a fix or mitigation plan after triage.

## Secrets

- Never commit SIP passwords. Use `password_env` (CI, Docker, Kubernetes Secrets), `password_file` (mode 600) or `password_keyring` (desktop). See [docs/configuration.md](docs/configuration.md#secrets).
- PhoneSimul warns when a config holds a plaintext `auth_password`, and on POSIX when the file is readable by others.
- `phonesimul config show` masks passwords. Passwords are excluded from object representations, so they do not end up in logs.
- SIP traces (`--trace-file`, GUI trace) contain `Authorization` headers (digest responses, not passwords), phone numbers and hostnames. Treat them as sensitive.

## Plugins

Plugins are ordinary Python code running with PhoneSimul's privileges.

- Only list directories you control in `plugins.dirs`.
- Pin plugin names with `plugins.allow` on shared machines, or disable plugins with `plugins.enabled: false`.
- Installed packages exposing the `phonesimul.plugins` entry point are loaded too. Turn that off with `plugins.entry_points: false`.

## TLS and SRTP

- `security.tls_verify_server` defaults to `true`. Provide your CA with `tls_ca_file` rather than disabling verification.
- Use `transport: tls` with `srtp_mode: mandatory` for encrypted signalling and media.

## Header injection

Custom header values and template results are validated: CR, LF and NUL are rejected, and the stack-managed headers cannot be overridden. Untrusted input (e.g. scenario variables supplied by other systems) therefore cannot inject extra SIP headers or messages.

## Operational safety

- Set `engine.max_call_duration` on unattended systems, so a call to a toll or IVR number cannot stay up forever.
- Registration retries stop after `reg_max_auth_failures` rejected attempts, to avoid account lockouts.
- Run as a non-root user. The Docker image does, and no feature needs privileged ports.
- Only load-test systems you are authorized to test.
