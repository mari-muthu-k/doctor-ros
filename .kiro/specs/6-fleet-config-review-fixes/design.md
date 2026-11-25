# Design

`FleetConfigService` will validate the recorded analysis before it reads the Fleet Interface. The gate verifies that `migration/analysis.json` is a mapping with a completed outcome (`success` or `incomplete`); any missing, malformed, or failed record produces a fleet-config failure diagnostic that directs the operator to `analyze`.

`decode_pgm` will preserve Netpbm's one-whitespace-byte rule. When the byte count after the parsed header is exactly one greater than the declared P5 raster length and the next bytes are CRLF, it will consume both delimiter bytes; otherwise it will consume only the first whitespace byte. This preserves all raster bytes for CRLF headers without treating a valid first-pixel whitespace value as header data.

Both changes remain isolated to fleet-config behavior. They add focused regression tests and preserve the existing stage commit and map-validation flow.
