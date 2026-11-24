# Design

`FleetConfigService` will validate the recorded analysis before it reads the Fleet Interface. The gate verifies that `migration/analysis.json` is a mapping with `outcome: success`; any missing, malformed, or non-successful record produces a fleet-config failure diagnostic that directs the operator to `analyze`.

`decode_pgm` will advance past the full whitespace delimiter following the P5 header. The parser already records the index immediately after `maxval`; the change will consume the adjacent whitespace bytes, preserving all raster bytes for both LF and CRLF headers.

Both changes remain isolated to fleet-config behavior. They add focused regression tests and preserve the existing stage commit and map-validation flow.
