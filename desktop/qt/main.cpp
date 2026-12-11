#include "window.h"
#include <QApplication>
#include <QCommandLineParser>
#include <QFileInfo>
#include <QDir>

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QCommandLineParser parser;
    parser.setApplicationDescription("FUUL native read-only desktop candidate");
    parser.addHelpOption();
    parser.addOption({{"b", "backend"}, "Absolute Rust reader executable", "path"});
    parser.addOption({{"d", "database"}, "Existing absolute projects.sqlite3", "path"});
    parser.addOption({"reference-test", "Run real offline GUI fixture interactions", "output"});
    parser.process(app);
    const QFileInfo backend(parser.value("backend"));
    const QFileInfo db(parser.value("database"));
    if (!backend.isAbsolute() || !backend.isFile() || !db.isAbsolute() || !db.isFile()) {
        qCritical("Existing absolute backend and database paths are required");
        return 2;
    }
    Window window(backend.canonicalFilePath(), db.canonicalFilePath());
    window.show();
    if (parser.isSet("reference-test")) {
        const auto output = parser.value("reference-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runReferenceTest(window, output);
    }
    return app.exec();
}
