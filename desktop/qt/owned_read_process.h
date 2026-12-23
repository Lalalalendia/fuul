#pragma once
#include <QProcess>
#include <QSet>
#include <QStringList>

// Single GUI-thread registry for the known query-only Rust card adapters.
// The main persistent reader has its separate EOF/join protocol. No browser,
// provider, arbitrary process or production worker is admitted by this guard.
class OwnedReadProcess final : public QProcess {
public:
    explicit OwnedReadProcess(QObject *parent = nullptr) : QProcess(parent) {
        instances_.insert(this);
        connect(this, qOverload<int, QProcess::ExitStatus>(&QProcess::finished),
                this, [](int code, QProcess::ExitStatus status) {
            if (supervised_ && code == 0 && status == QProcess::NormalExit) ++successful_;
        });
    }

    ~OwnedReadProcess() override {
        // Do not mistake the base destructor's emergency process termination
        // for proved quiescence. Existing owners must join their local child.
        if (supervised_ && state() != QProcess::NotRunning) uncertain_ = true;
        instances_.remove(this);
    }

    static void beginSupervised(const QString &program, const QString &database) {
        supervised_ = true;
        program_ = program;
        database_ = database;
    }

    void start(OpenMode mode = ReadWrite) {
        if (supervised_ && (draining_ || !admitted())) {
            uncertain_ = true;
            return;
        }
        QProcess::start(mode);
    }

    static bool allStopped() {
        if (uncertain_) return false;
        for (const auto *process : instances_)
            if (process->state() != QProcess::NotRunning) return false;
        return true;
    }

    static bool beginDrain() {
        draining_ = true;
        return allStopped();
    }

    static int successfulExits() { return successful_; }

private:
    bool admitted() const {
        const auto args = arguments();
        if (program() != program_ || args.size() < 4 || args[1] != database_) return false;
        const auto command = args[0];
        if (command == "--card-publication") return args.size() == 5;
        if (command == "--card-term-consistency") return args.size() == 4;
        return command == "--card-read" || command == "--card-metrics"
            || command == "--card-quick-review" || command == "--card-chapter";
    }

    inline static QSet<const OwnedReadProcess *> instances_;
    inline static QString program_, database_;
    inline static bool supervised_ = false, draining_ = false, uncertain_ = false;
    inline static int successful_ = 0;
};
