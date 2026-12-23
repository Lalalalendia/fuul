#pragma once
#include <QHash>
#include <QJsonArray>
#include <QJsonObject>

// UI projection of the owned Rust batch protocol; never writes SQLite.
class BatchProtocol final {
public:
    enum Reply { NoReply, Continue, Cancel, Fault };
    BatchProtocol(const QJsonArray &chapters,int workers,bool resume,const QJsonArray &waves={},bool recovery=false,int repairPrefix=-1);
    Reply accept(const QJsonObject &message,bool stop);
    bool confirmed() const;
    bool cancelled() const;
    QString terminalStatus() const { return terminalStatus_; }
    int saved() const { return done_ < 0 ? 0 : done_; }
    int knownSaved() const { return done_; }
    int activeWidth() const { return width_; }
    int total() const { return static_cast<int>(chapters_.size()); }
private:
    enum Phase { Ready, Translating, Joined, Committing, Stopped, Finished, Broken };
    Reply fail();
    Reply terminal(const QJsonObject &message);
    Reply translate(int done,bool stop);
    Reply joined(const QJsonObject &message,int done);
    Reply commit(int done,bool stop);
    Reply savedChapter(const QJsonObject &message,int done);
    Reply acknowledge(bool stop,Phase next);
    bool receipts(const QJsonObject &message,int done) const;
    QJsonArray chapters_;
    QHash<qint64,qint64> revisions_;
    int workers_,done_,width_=0,completed_=0;
    bool resume_,live_,recovery_,repair_,cancelled_=false,confirmed_=false;
    QString terminalStatus_;
    QHash<int,int> waveWidths_;
    Phase phase_=Ready;
};
