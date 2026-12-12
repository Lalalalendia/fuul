#include "update_dialog.h"
#include <QApplication>
#include <QCommandLineParser>
#include <QDir>
#include <QFileInfo>

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QCommandLineParser parser;
    parser.setApplicationDescription("FUUL isolated updater dialog candidate");
    parser.addHelpOption();
    parser.addOption({"backend", "Absolute local Rust update bridge executable", "path"});
    parser.addOption({"reference-test", "Run real offline Qt interaction test", "output"});
    parser.process(app);
    const QFileInfo backend(parser.value("backend"));
    if (!backend.isAbsolute() || !backend.isFile()) return 2;
    UpdateDialog dialog(backend.canonicalFilePath());
    dialog.show();
    if (parser.isSet("reference-test")) {
        const auto output = parser.value("reference-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runUpdateReferenceTest(dialog, output);
    }
    return app.exec();
}
