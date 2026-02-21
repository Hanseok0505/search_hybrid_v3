# Project-specific policy overrides

This directory enables **per-project overrides** for pipeline policies without changing global defaults.

## How it works

If a policy file is configured as:

- `config/extraction_policy.yaml`
- `config/softlink_policy.yaml`
- `config/security_rules.yaml`
- `config/taxonomy_rules.yaml`
- `config/link_rules.yaml`

Then the system will **automatically** check:

`config/projects/{PROJECT_ID}/{same_filename}`

If that file exists, it is used for that `PROJECT_ID`. Otherwise the global default is used.

The base directory can be changed via:

- `POLICY_PROJECT_DIR` (default: `config/projects`)

## Example

For `PROJECT_ID = PJT-2025-001`:

- `config/projects/PJT-2025-001/softlink_policy.yaml`
- `config/projects/PJT-2025-001/extraction_policy.yaml`

