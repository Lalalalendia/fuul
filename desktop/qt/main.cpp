#include "window.h"
#include "project_card.h"
#include "workspace_startup.h"
#include <QApplication>
#include <QCommandLineParser>
#include <QFileInfo>
#include <QDir>
#include <cstdio>

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QCommandLineParser parser;
    parser.setApplicationDescription("FUUL native desktop candidate (read-only by default)");
    parser.addHelpOption();
    parser.addOption({"portable-health-check", "Read-only startup check of an existing profile", "database"});
    parser.addOption({"resume-live-profile", "Open a previously admitted profile in place", "directory"});
    parser.addOption({"workspace-reference-test", "Test the ordinary local preview startup on an isolated root", "root"});
    parser.addOption({{"b", "backend"}, "Absolute Rust reader executable", "path"});
    parser.addOption({{"d", "database"}, "Existing absolute projects.sqlite3", "path"});
    parser.addOption({"fixture-write", "Enable the disposable fixture-only write gate"});
    parser.addOption({"managed-disposable-profile", "One owner with scoped local writes and sequential disposable jobs"});
    parser.addOption({"collection-executor", "Absolute disposable source collection executor", "path"});
    parser.addOption({"collection-worker", "Absolute disposable browser worker", "path"});
    parser.addOption({"collection-origin", "Exact loopback fixture origin", "origin"});
    parser.addOption({"collection-test", "Exercise real disposable Qt collection", "output"});
    parser.addOption({"translation-executor", "Absolute disposable recorded translation executor", "path"});
    parser.addOption({"translation-live-pilot", "Explicit Gemini pilot on a disposable copy with reviewed admission"});
    parser.addOption({"translation-job-test", "Exercise real Qt recorded translation", "output"});
    parser.addOption({"translation-batch-executor", "Absolute disposable batch executor", "path"});
    parser.addOption({"translation-batch-live-pilot", "Explicit Gemini batch on a disposable profile only"});
    parser.addOption({"translation-batch-test", "Exercise real Qt recorded batch and resume", "output"});
    parser.addOption({"translation-batch-recovery-test", "Exercise native credential-free retained response recovery", "output"});
    parser.addOption({"publication-reference-test", "Exercise query-only publication review", "output"});
    parser.addOption({"publication-lab-executor", "Absolute recorded-only disposable publication executor", "path"});
    parser.addOption({"update-backend", "Explicit absolute local updater candidate bridge", "path"});
    parser.addOption({"update-reference-test", "Exercise integrated updater in an isolated read-only GUI", "output"});
    parser.addOption({"update-health-probe", "Disposable installed GUI startup receipt", "path"});
    parser.addOption({"update-health-nonce", "One-time startup nonce", "nonce"});
    parser.addOption({"update-health-live", "Supervised disposable read-only GUI session"});
    parser.addOption({"update-health-offer", "Supervisor-admitted disposable update version", "version"});
    parser.addOption({"reference-test", "Run real offline GUI fixture interactions", "output"});
    parser.addOption({"card-reference-test", "Run real offline project card interactions", "output"});
    parser.addOption({"card-write-test", "Exercise source-copy saving on a disposable profile", "output"});
    parser.addOption({"card-translation-write-test", "Exercise manual translation saving on a disposable profile", "output"});
    parser.addOption({"card-glossary-write-test", "Exercise manual glossary saving on a disposable profile", "output"});
    parser.process(app);
    if (app.arguments().size() == 1) return runWorkspace();
    if (parser.isSet("portable-health-check")) {
        if (app.arguments().size()!=3 || !QDir::isAbsolutePath(parser.value("portable-health-check"))) return 2;
        return runPortableHealthCheck(parser.value("portable-health-check"));
    }
    if (parser.isSet("resume-live-profile")) {
        if (app.arguments().size()!=3 || !QDir::isAbsolutePath(parser.value("resume-live-profile"))) return 2;
        return runWorkspace({},parser.value("resume-live-profile"));
    }
    if (parser.isSet("workspace-reference-test")) {
        if (app.arguments().size() != 3 || !QDir::isAbsolutePath(parser.value("workspace-reference-test"))) return 2;
        return runWorkspace(parser.value("workspace-reference-test"));
    }
    const bool managed=parser.isSet("managed-disposable-profile");
    if (managed && (parser.isSet("fixture-write") || parser.isSet("update-backend")
        || parser.isSet("update-health-probe") || parser.isSet("translation-live-pilot")
        || parser.isSet("translation-batch-live-pilot"))) return 2;
    if (parser.isSet("update-health-live") && !parser.isSet("update-health-probe")) return 2;
    if (parser.isSet("update-health-offer") && !parser.isSet("update-health-live")) return 2;
    const QFileInfo backend(parser.value("backend"));
    const QFileInfo db(parser.value("database"));
    if (!backend.isAbsolute() || !backend.isFile() || !db.isAbsolute() || !db.isFile()) {
        qCritical("Existing absolute backend and database paths are required");
        return 2;
    }
    // Validate the supervisor ticket before starting even the read-only
    // bridge; health mode cannot be used against an unmarked profile.
    if (parser.isSet("update-health-probe")
        && (parser.isSet("fixture-write") || !parser.isSet("update-backend")
            || !validateUpdateBootProbe(db.canonicalFilePath(), parser.value("update-health-probe"),
                                        parser.value("update-health-nonce")))) {
        std::fputs("HOLD: invalid installed GUI startup admission\n", stderr);
        return 32;
    }
    const bool collection = parser.isSet("collection-executor") ||
        parser.isSet("collection-worker") || parser.isSet("collection-origin");
    if (collection && (parser.isSet("fixture-write") || parser.isSet("update-backend") ||
        parser.isSet("update-health-probe") || !parser.isSet("collection-executor") ||
        !parser.isSet("collection-worker") || !parser.isSet("collection-origin"))) return 2;
    if (parser.isSet("collection-test") && !collection) return 2;
    const bool translation=parser.isSet("translation-executor");
    if (translation && (parser.isSet("fixture-write") || parser.isSet("update-backend") ||
        parser.isSet("update-health-probe"))) return 2;
    const bool livePilot=parser.isSet("translation-live-pilot");
    if (livePilot && (!translation || collection || parser.isSet("translation-job-test"))) return 2;
    if (parser.isSet("translation-job-test") && (!translation || collection)) return 2;
    const bool batch=parser.isSet("translation-batch-executor");
    if (batch && ((!managed && collection) || translation || parser.isSet("fixture-write")
        || parser.isSet("update-backend") || parser.isSet("update-health-probe")
        || (!managed && parser.isSet("publication-reference-test")))) return 2;
    const bool liveBatch=parser.isSet("translation-batch-live-pilot");
    if (liveBatch && !batch) return 2;
    if (parser.isSet("translation-batch-test") && !batch) return 2;
    if (parser.isSet("translation-batch-recovery-test") &&
        (!liveBatch || parser.isSet("translation-batch-test"))) return 2;
    if (parser.isSet("publication-reference-test") && ((!managed && (collection || translation)) || parser.isSet("fixture-write")
        || parser.isSet("update-backend") || parser.isSet("update-health-probe"))) return 2;
    const bool publicationLab=parser.isSet("publication-lab-executor");
    if (publicationLab && ((!managed && (collection || translation || batch)) || parser.isSet("fixture-write")
        || parser.isSet("update-backend") || parser.isSet("update-health-probe"))) return 2;
    Window window(backend.canonicalFilePath(), db.canonicalFilePath(), parser.isSet("fixture-write"),managed);
    if (publicationLab && !window.configurePublicationLab(parser.value("publication-lab-executor"))) return 2;
    if (collection && !window.configureCollection(parser.value("collection-executor"),
        parser.value("collection-worker"), parser.value("collection-origin"))) return 2;
    if (translation && !window.configureTranslation(parser.value("translation-executor"),livePilot)) return 2;
    if (batch && !window.configureBatch(parser.value("translation-batch-executor"),liveBatch)) return 2;
    if (parser.isSet("update-backend")) {
        const QFileInfo updater(parser.value("update-backend"));
        if (parser.isSet("fixture-write") || !updater.isAbsolute() || !updater.isFile()
            || updater.canonicalFilePath() == backend.canonicalFilePath()
            || updater.canonicalFilePath() == db.canonicalFilePath()
            || !window.configureUpdateEntry(updater.canonicalFilePath())) return 2;
    }
    if (parser.isSet("update-health-live")) window.restrictSupervisedSession();
    window.show();
    if (parser.isSet("translation-batch-recovery-test")) {
        const auto output=parser.value("translation-batch-recovery-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runBatchTest(window,output,true);
    }
    if (parser.isSet("translation-batch-test")) {
        const auto output=parser.value("translation-batch-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runBatchTest(window,output);
    }
    if (parser.isSet("translation-job-test")) {
        const auto output=parser.value("translation-job-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runTranslationTest(window,output);
    }
    if (parser.isSet("publication-reference-test")) {
        const auto output=parser.value("publication-reference-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runPublicationTest(window,output);
    }
    if (parser.isSet("collection-test")) {
        const auto output=parser.value("collection-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runCollectionTest(window,output);
    }
    if (parser.isSet("update-health-probe")) {
        if (!parser.isSet("update-backend") || parser.isSet("fixture-write")) return 2;
        return runUpdateBootProbe(window, db.canonicalFilePath(), parser.value("update-health-probe"),
                                  parser.value("update-health-nonce"), parser.isSet("update-health-live"),
                                  parser.value("update-health-offer"));
    }
    if (parser.isSet("update-reference-test")) {
        const auto output = parser.value("update-reference-test");
        if (!parser.isSet("update-backend") || parser.isSet("fixture-write") || !QDir::isAbsolutePath(output)) return 2;
        return runIntegratedUpdateTest(window, output);
    }
    if (parser.isSet("reference-test")) {
        const auto output = parser.value("reference-test");
        if (!QDir::isAbsolutePath(output)) return 2;
        return runReferenceTest(window, output);
    }
    if (parser.isSet("card-reference-test")) {
        const auto output = parser.value("card-reference-test");
        if (!QDir::isAbsolutePath(output) || parser.isSet("fixture-write")) return 2;
        return runCardTest(window, output);
    }
    if (parser.isSet("card-write-test")) {
        const auto output=parser.value("card-write-test");
        if (!QDir::isAbsolutePath(output) || !(parser.isSet("fixture-write") || managed)) return 2;
        return runCardTest(window,output,true);
    }
    if (parser.isSet("card-translation-write-test")) {
        const auto output=parser.value("card-translation-write-test");
        if (!QDir::isAbsolutePath(output) || !(parser.isSet("fixture-write") || managed)) return 2;
        return runCardTest(window,output,false,true);
    }
    if (parser.isSet("card-glossary-write-test")) {
        const auto output=parser.value("card-glossary-write-test");
        if (!QDir::isAbsolutePath(output) || !(parser.isSet("fixture-write") || managed)) return 2;
        return runCardTest(window,output,false,false,true);
    }
    return app.exec();
}
