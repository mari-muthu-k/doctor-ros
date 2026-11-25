# Fleet Config Review Bugfixes

## Require completed analysis

### Current Behavior

`fleet-config` accepts any parseable `migration/fleet/fleet-interface.yaml`. A missing or unsuccessful `migration/analysis.json` only leaves the inventory empty, so a stale or hand-created interface can produce Open-RMF artifacts.

### Expected Behavior

`fleet-config` requires a valid completed analysis record before it accepts the Fleet Interface.

#### Acceptance criteria

- With a valid Fleet Interface but no analysis record, the stage commits a `failure`, reports a diagnostic directing the operator to `analyze`, produces no RMF artifacts, and does not rewrite the profile.
- With an analysis record whose outcome is neither `success` nor `incomplete`, behavior is the same.
- A completed analysis (`success` or `incomplete`) continues through the existing fleet-config flow.

### Unchanged Behavior

Spec 1 and Spec 2 behavior remains unchanged. Fleet-config still writes a skeleton only after it has confirmed completed analysis, and it still commits every fleet-config outcome through `StageCommitter`.

## Decode CRLF P5 headers correctly

### Current Behavior

The P5 decoder skips exactly one byte after `maxval`. For a CRLF header it reads the LF byte as the first image sample.

### Expected Behavior

The P5 decoder follows the Netpbm single-whitespace rule, except that it recognizes a CRLF delimiter only when the bytes remaining after the parsed header are exactly one byte longer than the declared raster. This prevents an LF byte from becoming the first CRLF image sample without discarding a legitimate first-pixel whitespace value.

#### Acceptance criteria

- A P5 image whose header ends with CRLF and whose remaining bytes are `width * height + 1` decodes every sample at its original position.
- A valid LF-header P5 image whose first pixel has value `10` still reads that first pixel as `10`.
- Occupancy derived from the CRLF image identifies the correct cells.
- Existing LF-header P5, P2, and 16-bit PGM behavior remains unchanged.

### Unchanged Behavior

Spec 1 and Spec 2 behavior remains unchanged. Map loading stays pure Python and retains the existing supported P2/P5 formats and validation diagnostics.
