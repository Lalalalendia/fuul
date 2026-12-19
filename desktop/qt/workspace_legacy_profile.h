#pragma once
#include <QStringList>

// Read-only, bounded discovery. Import and authority remain in the Rust bridge.
QStringList legacyProfileCandidates();
bool isLiveWorkspace(const QString &root);
int runLegacyDiscoveryTest(const QString &root);
