# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.2] - 2026-12-18

### Fixed

- Account for Home Assistant timer rounding so cloud status checks do not
  skip a refresh just before the one-minute mark.
- Wait for fresh local reports after MQTT reconnects. Respect offline and
  read-only companion responses while retaining independent cloud fallback.
- Check the reported volume limit when starting music. Allow stop without
  reapplying a cached volume.
- Preserve broker trust during certificate repair. Verify replacement cloud
  credentials when Automatic mode cannot reach the local broker.
- Prevent in-flight retries and endpoint discovery from starting a provider
  while Home Assistant unloads the entry.
- Keep local state and controls connected during media retries. Convert video
  frames to BGR only when generating a snapshot.
- Restore RTSP publishing with FFmpeg 9 by using its default input queues.

## [0.3.1] - 2026-12-18

### Fixed

- Apply local shadow and live reports in arrival order. Keep partial fields
  and prevent an older raw report from restoring a deleted value in HA.
- Reject bridge commands with HTTP 503 when local MQTT disconnects or the
  crib reports that it is offline.
- Keep scheduled health, liveness and retry checks running during MQTT traffic.
- Refresh the Python 3.14 base and Debian packages including FFmpeg, glibc,
  zstd and shadow to address published image security findings.

### Changed

- Use aiortc 1.17.1's native DTLS negotiation and decoder recovery.
- Update opt-in error reporting to Sentry SDK 3 with private data collection
  and automatic integrations disabled.

## [0.3.0] - 2026-11-21

### Fixed

- Update certifi and dnspython to address upstream security advisories.
- Update apt, Brotli, Expat, librsvg, and zlib in the media bridge image
  to address findings from the published image security scan.

### Changed

- Require Python 3.11 or newer for the optional media bridge. The standalone
  client used by Home Assistant retains Python 3.10 support.
- Refresh Python dependencies, pinned CI actions, and the Python 3.14 bridge
  image. Defer Python 3.15 until the locked native dependencies provide wheels.

## [0.2.10] - 2026-10-11

### Fixed

- Accept Android 2.60.12 local ICE messages with `ice` or `iceMsg` and
  sessionless candidates addressed to the active stream. Reject messages for
  other streams, stale sessions, and our own candidate echoes.
- Update the companion's locked PyJWT and urllib3 dependencies to address
  upstream security advisories, refresh the pinned Python container base, and
  update inherited liblzma5 for newly available Debian fixes.

### Changed

- Refresh supported Python dependencies, build-stage uv, and pinned CI actions.
- Test Home Assistant 2026.10.1 alongside the existing 2026.6.0 minimum.

## [0.2.9] - 2026-09-09

### Fixed

- Require fresh crib/service liveness before enabling cloud commands. An AWS
  MQTT connection or cached shadow alone no longer implies an active crib.
- Retain the previous device registration during certificate repair, and
  clean up newly created registrations when setup or repair is cancelled.
- Release stopped MQTT client references after failed streaming sessions so
  file descriptors do not accumulate while tracebacks remain alive.
- Bound HTTP worker creation and discovery callback reads, and tolerate
  malformed session IDs and optional SDP fields in video signaling.

### Changed

- Share authentication, state normalization, and broker certificate validation
  between the client and media companion while retaining legacy state aliases.
- Include open file descriptor counts in optional, label-free bridge metrics.
- Clarify that initial broker CA pinning requires a trusted network, and that
  native Home Assistant wake recording provides short, best-effort pre-roll.

## [0.2.8] - 2026-09-09

### Fixed

- Keep the Connectivity sensor available and reporting disconnected during
  coordinator failures, without making stale crib readings available.
- Exclude raw bridge response bodies and transport exception text from command
  errors, including their displayed tracebacks.

### Changed

- Support Home Assistant 2026.6.0 and newer. The minimum now follows the
  certificate repair API requirement; CI tests it alongside 2026.9.1.
- Refresh the pending HACS submission's release links as part of each release.

## [0.2.7] - 2026-09-09

### Fixed

- Limit Home Assistant diagnostics to operational fields so account names,
  child names, device identifiers, and future private config fields stay out.
- Reuse a saved media bearer token only when the endpoint's origin is unchanged.
- Join pending MQTT connection work before finishing cancellation or shutdown,
  and share cleanup between concurrent stop calls.
- Stop providers and unload partial platforms when Home Assistant setup fails.
- Reject malformed MQTT encodings without terminating the callback or logging
  nursery payloads, and fall back when cloud IP-discovery JSON is malformed.
- Return an authentication error in the setup flow for blank credentials.

### Changed

- Remove pip, uv, and uvx from the final bridge runtime image and update the
  isolated build-stage uv tool.
- Build and smoke-test each final image on its native architecture; retain full
  vulnerability reports and block fixable high/critical findings.
- Scan the latest published image weekly for both supported architectures.
- Require version parity and all artifact checks before either release publish;
  publish the tested images without rebuilding them.
- Test the integration against Home Assistant 2026.8.0 and 2026.9.1.

## [0.2.6] - 2026-09-06

### Fixed

- Prevent an illegal-instruction fault on ARM64 hypervisors that advertise
  OpenSSL CPU capabilities they cannot execute.
- Import native runtime dependencies while building each bridge architecture so
  an unusable image cannot pass CI or be published.

## [0.2.5] - 2026-09-06

### Added

- Publish and validate the optional bridge image for both `linux/amd64` and
  `linux/arm64`.

## [0.2.4] - 2026-09-05

### Fixed

- Limit the unpublished root source distribution to installable bridge sources
  and required package metadata so local scratch files cannot enter a future
  package artifact.

## [0.2.3] - 2026-09-05

### Added

- Check the example environment and Compose bridge versions as part of static
  tests and tag release validation.

### Changed

- Use the packaged client registration and secure credential materialization
  flow from the standalone certificate helper.
- Document that the optional published bridge image currently targets amd64.
- Keep Home Assistant runtime tests in their existing isolated environment so
  Dependabot can update the bridge/client lockfile without conflicting with
  Home Assistant's exact dependency pins.

### Fixed

- Synchronize local MQTT command publication with shutdown detachment so a
  concurrent bridge restart cannot dereference a removed Paho client.
- Ignore local state-client callbacks after shutdown begins.
- Complete state-only MQTT client cleanup even when Paho disconnect or loop
  shutdown reports an error.
- Remove temporary Home Assistant credential files even when provider cleanup
  fails, while preserving the original cleanup error.
- Reject malformed and out-of-range media companion ports without crashing or
  treating the input as a request to remove media.
- Keep the copied example environment on the same bridge version as the
  integration release.
- Stage credential files before replacing an existing bundle, preserve its
  pinned broker CA, and remove the new cloud registration when the standalone
  helper cannot save them.

## [0.2.2] - 2026-09-05

### Added

- Expose opt-in Prometheus metrics for the bridge process thread count and
  container cgroup PID usage.

### Fixed

- Stop and detach each MQTT network loop before asynchronous shutdown work so
  supervisor retries cannot retain client threads after a failure.
- Ignore late MQTT callbacks during shutdown instead of repopulating pending
  signaling state.
- Release PyAV snapshot decoders between connection attempts to prevent codec
  worker threads from accumulating across retries.

## [0.2.1] - 2026-09-04

### Added

- Test the Home Assistant integration against both the declared 2026.8.0
  minimum and the current 2026.9.0 release, including a state-only import with
  no optional media dependencies installed.
- Document the repeatable maintainer-run live crib release gate and exact
  Home Assistant entity surface.

### Changed

- Use obvious `your_crib` placeholders in the wake recorder example because
  Home Assistant derives entity IDs from each user's crib name.
- Recheck provisioned client certificates at their warning and expiration
  boundaries instead of only when the integration is loaded.

### Fixed

- Load and unload the optional camera platform only when media is configured,
  so state-only HACS installations do not import FFmpeg, stream, or TurboJPEG.
- Reload a successfully repaired entry only through its update listener.
- Preserve cloud authentication failures after a rejected credential refresh
  so Home Assistant starts reauthentication instead of reporting a generic API
  outage.
- Run the first cloud REST fallback poll immediately, including when Home
  Assistant starts on a freshly booted host.
- Continue Automatic setup with cloud connectivity when local discovery or
  broker verification fails, and roll back new registrations when Local-only
  setup or certificate download fails.
- Quote RTSP inputs passed to FFmpeg and reject URLs containing literal
  whitespace or control characters.

## [0.2.0] - 2026-09-04

### Added

- Home Assistant Repairs for missing, invalid, expired, and soon-to-expire
  provisioned client certificates, with in-place reprovisioning.
- An explicit cloud-registration cleanup action that verifies and removes only
  the current integration's device ID before deleting its config entry.

### Changed

- Explain credential retention and private-key storage for the selected
  connection mode directly in the setup flow.
- Register new certificate clients with randomized Android-style device names
  instead of an identifying Home Assistant label.
- Use the Android app's empty pre-Firebase token state because the integration
  doesn't implement push notifications.

### Fixed

- Retain and observe connection-error shutdown tasks so unload waits for local
  MQTT cleanup and shutdown failures are logged.
- Limit cloud authentication and certificate-download recovery to expected
  provider failures so unexpected errors remain visible.

### Security

- Require HTTPS for non-private media companion destinations and explicit
  consent before accepting HTTP on a private network.
- Require a validated pinned broker CA for local MQTT instead of disabling TLS
  hostname verification when a pin is missing.

## [0.1.0] - 2026-08-29

### Added

- A standalone, media-free `cradlewise-client` Python distribution.
- Automatic local-first/cloud-fallback, local-only, and cloud-only Home
  Assistant connection modes.
- In-place mode reconfiguration, account reauthentication, local broker
  certificate pinning, and local endpoint rediscovery.
- An optional media companion flow; no camera or media dependency is created
  for consumers who do not configure it.
- A guarded `cradlewise-pin-mqtt-ca` command for validating and pinning the
  Greengrass v2 MQTT core CA.
- Optional official Cradlewise Data API polling for six daily sleep metrics.
- File-backed secrets for cloud credentials and the official Data API token.
- Authenticated bridge status, snapshot, and command endpoints.
- Authenticated RTSP publishing and reading through MediaMTX.
- Home Assistant config flow, diagnostics, controls, camera, and wake recorder.
- Reproducible bridge container builds and GHCR publishing in CI.
- A versioned, authenticated bridge `/info` contract for compact HA setup.
- Opt-in authenticated Prometheus metrics with no identifying labels.
- Opt-in Sentry-compatible fatal error reporting with privacy redaction.
- A dedicated `/live` probe that keeps API routing available during media
  outages without weakening semantic `/health` checks.

### Changed

- Renamed the unreleased Home Assistant domain from `cradlewise_local` to
  `cradlewise` before public HACS release.
- Reduced the Home Assistant registry surface from 113 entities to 30 without
  media or 31 with media; raw and internal entities are no longer created.
- Local MQTT, WebRTC, and RTSP failures now reconnect with bounded backoff
  without stopping the status API or optional cloud polling.
- A previously healthy stream now retries with the initial delay instead of
  inheriting an outage's maximum reconnect delay.
- Starting music in smart mode now selects the same default sound level as the
  Android app when no smart level has been chosen yet.
- Bound the bridge HTTP server to loopback by default and required a bearer
  token for non-loopback deployments.
- Report upstream HTTP 403 responses as bridge API failures instead of
  incorrectly identifying them as rejected bearer tokens.
- Move MQTT TLS setup and credential-file materialization off Home Assistant's
  event loop.
- Restrict runtime credential directories to mode `0700` and every materialized
  certificate, private key, and device-ID file to mode `0600`.
- Keep an optional companion camera available in Cloud only mode while using
  cloud exclusively for state and controls, with authenticated companion
  health used only for camera availability.
- Reload a reconfigured or reauthenticated entry once through its update
  listener instead of scheduling a second reload.
- Return safe redacted diagnostics while an entry is temporarily unloaded
  during a reload.

[Unreleased]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.3.2...HEAD
[0.3.2]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.2.10...v0.3.0
[0.2.3]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/caffeineflo/cradlewise-home-assistant/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/caffeineflo/cradlewise-home-assistant/releases/tag/v0.1.0
