# FUUL M10E — native updater dialog candidate

This is a standalone candidate using the same Qt Widgets SDK and child-process model as M08, not yet integrated into the main desktop target. It is not a visual redesign of the existing FUUL project/chapter screens. It introduces a new dialog for the new updater feature.

Build the Rust fuul_update_bridge binary, then build this directory with CMake and the reviewed Qt SDK. Launch fuul-updater-qt with --backend and the absolute trusted local bridge path. The current production publisher key is deliberately unset; the check command returns HOLD without contacting the network. The dialog displays state and bounded progress fields; apply/restart is visibly disabled. No database or live profile is opened. Do not copy this candidate over an existing FUUL installation.

The M10 native Qt CI runs the real process/GUI test and saves screenshots for inspection. It checks the HOLD case and graceful child shutdown; successful network download, actual first-frame launch confirmation, production installation, and integration into the real main window remain untested here.
