# Fleet Config PR Review

Scope: `verify_migration...HEAD`, limited to changed production files under `src/doctor_ros/`. Tests, fixtures, and `.kiro` content were read only to verify behavior and requirements.

| Finding | Location | Severity | Failing scenario | Fix |
| --- | --- | --- | --- | --- |
| Fleet configuration accepts a Fleet Interface that was not produced by a completed analysis. | `src/doctor_ros/services/fleet_config.py:103-116, 208-218` | High | A repository has a syntactically valid hand-created or stale `migration/fleet/fleet-interface.yaml`, a valid profile, and maps, but no `migration/analysis.json` or an unsuccessful analysis record. `fleet-config` generates artifacts instead of directing the operator to `analyze`. | Require a valid completed analysis record before loading the Fleet Interface; commit the failure outcome without generating or mutating the profile. |
| Binary P5 PGM maps with CRLF after `maxval` decode their raster one byte late. | `src/doctor_ros/fleet/maps.py:117-132` | Medium | A legal header ending `255\r\n` causes the decoder to retain `\n` as the first sample and discard the actual last sample. Occupancy and lane validation can therefore accept a blocked lane or reject a free lane. | Consume the complete required whitespace delimiter after the P5 header before reading raster bytes. |

## Non-findings

- Profile coordinates are explicitly map-frame metres in the Fleet Config design. Generation preserves those coordinates while map resolution and origin are used to interpret occupancy and validate lanes, so this does not establish a map-coordinate defect.
- Existing validation covers disconnected graphs, start/charger reachability, lanes outside maps, occupied-cell crossings, unsupported task types, and transform conflicts.
- Generation and renderers sort their data, and the existing permutation test confirms deterministic output.
- The changed CLI and MCP adapters both use `FleetConfigService`; their config-path validation and CLI success-only exit behavior match the requirements.
- Unsupported rules are rendered in `assumptions.md` and excluded from generated output. Artifact policy bounds fleet-config output to `migration/fleet/`.
