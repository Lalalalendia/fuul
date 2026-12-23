#include "batch_protocol.h"
#include <algorithm>

BatchProtocol::BatchProtocol(const QJsonArray &chapters,int workers,bool resume,const QJsonArray &waves,bool recovery,int repairPrefix)
    : chapters_(chapters),workers_(workers),done_(repairPrefix>=0?repairPrefix:(resume?-1:0)),
      resume_(resume),live_(!waves.isEmpty()),recovery_(recovery),repair_(repairPrefix>=0) {
    if (repair_ && (resume_ || live_ || recovery_ || done_>=total())) { fail(); return; }
    if (recovery_ && (!resume_ || live_)) { fail(); return; }
    if (!live_) return;
    if (resume_ || workers_<1 || workers_>8) { fail(); return; }
    int offset=0;
    for (const auto &wave:waves) {
        const auto assignments=wave.toObject()["assignments"].toArray();
        const int width=static_cast<int>(assignments.size());
        if (width<1 || width>workers_ || offset+width>total()) { fail(); return; }
        for (int i=0;i<width;++i) {
            if (assignments[i].toObject()["chapter_index"]!=chapters_[offset+i].toObject()["chapter_index"]) {
                fail(); return;
            }
        }
        waveWidths_.insert(offset,width);
        offset+=width;
    }
    if (offset!=total()) fail();
}

BatchProtocol::Reply BatchProtocol::fail() {
    phase_=Broken;
    confirmed_=false;
    cancelled_=false;
    return Fault;
}

BatchProtocol::Reply BatchProtocol::acknowledge(bool stop,Phase next) {
    phase_=stop?Stopped:next;
    return stop?Cancel:Continue;
}

BatchProtocol::Reply BatchProtocol::translate(int done,bool stop) {
    if (phase_!=Ready || done<0 || done>=total() || (done_>=0 && done!=done_)) return fail();
    done_=done;
    width_=live_?waveWidths_.value(done_,0):std::min(workers_,total()-done_);
    if (width_<=0) return fail();
    completed_=!live_ && workers_==1?1:0;
    return acknowledge(stop,Translating);
}

BatchProtocol::Reply BatchProtocol::joined(const QJsonObject &message,int done) {
    const auto joined=message["workers_joined"].toInteger(-1);
    const auto completed=message["completed"].toInteger(-1);
    if ((!live_ && workers_<=1) || phase_!=Translating || done!=done_ || joined!=width_
        || completed<0 || completed>joined) return fail();
    if (message.contains("outcomes")) {
        const auto outcomes=message["outcomes"].toArray();
        if (!live_ || !message["outcomes"].isArray() || outcomes.size()!=joined
            || message["automatic_retry"]!=QJsonValue(false)) return fail();
        int verified=0;
        for (const auto &value:outcomes) {
            if (!value.isObject()) return fail();
            const auto outcome=value.toObject();
            const auto state=outcome["state"].toString();
            if (state=="COMPLETED") ++verified;
            else if (state!="PROVIDER_STOP" && state!="NOT_COMPLETED" && state!="UNCONFIRMED") return fail();
            const auto code=outcome["http_status"];
            if (!code.isNull() && (code.toInteger(-1)<100 || code.toInteger(-1)>599)) return fail();
        }
        if (verified!=completed) return fail();
    }
    completed_=static_cast<int>(completed);
    phase_=Joined;
    return NoReply;
}

BatchProtocol::Reply BatchProtocol::commit(int done,bool stop) {
    if (recovery_) {
        if (phase_!=Ready || done<0 || done>=total() || (done_>=0 && done!=done_)) return fail();
        done_=done;
        width_=1;
        completed_=1;
        return acknowledge(stop,Committing);
    }
    const bool serial=!live_ && workers_==1 && phase_==Translating;
    if ((!serial && phase_!=Joined) || done_!=done || done_<0
        || done_>=total() || completed_<=0) return fail();
    return acknowledge(stop,Committing);
}

BatchProtocol::Reply BatchProtocol::savedChapter(const QJsonObject &message,int done) {
    if (phase_!=Committing || done_ < 0 || done!=done_+1 || done>total()) return fail();
    const auto chapter=chapters_[done_].toObject()["chapter_index"].toInteger();
    const auto revision=message["revision_id"].toInteger();
    if (message["chapter_index"].toInteger()!=chapter || revision<=0
        || revisions_.contains(chapter)) return fail();
    revisions_.insert(chapter,revision);
    done_=done;
    --width_;
    --completed_;
    phase_=width_==0?Ready:Joined;
    return NoReply;
}

bool BatchProtocol::receipts(const QJsonObject &message,int done) const {
    if (!message["saved"].isArray()) return false;
    const auto rows=message["saved"].toArray();
    if (done<0 || done>total() || rows.size()!=done) return false;
    for (int i=0;i<done;++i) {
        const auto row=rows[i].toObject();
        const auto expected=chapters_[i].toObject();
        const auto id=expected["chapter_index"].toInteger();
        const auto revision=row["revision_id"].toInteger();
        if (row["status"]!="DATABASE_SAVED" || row["chapter_index"].toInteger()!=id
            || row["source_hash"]!=expected["source_hash"] || revision<=0
            || row["production_authority"]!=QJsonValue(false)
            || (revisions_.contains(id) && revisions_.value(id)!=revision)) return false;
    }
    return true;
}

BatchProtocol::Reply BatchProtocol::terminal(const QJsonObject &message) {
    const auto done=message["done"].toInteger(-1);
    const auto status=message["status"].toString();
    const auto mode=repair_?QStringLiteral("live_repair"):(recovery_?QStringLiteral("live_recovery"):
        (live_?QStringLiteral("live"):QStringLiteral("replay")));
    if (message["job_kind"]!="translation_batch"
        || message["provider_mode"].toString()!=mode
        || (recovery_ && message["provider_starts"].toInteger(-1)!=0)
        || ((live_ || repair_) && message["automatic_retry"]!=QJsonValue(false))
        || message["worker_closed"]!=QJsonValue(true)
        || message["production_authority"]!=QJsonValue(false) || !receipts(message,static_cast<int>(done))) return fail();
    if (done_>=0 && done!=done_) return fail();
    if (done_<0 && (!resume_ || phase_!=Ready || (!recovery_ && done!=total()))) return fail();
    if (repair_) {
        const bool cancelled=status=="BATCH_CANCELLED" && phase_==Stopped
            && message["provider_attempts"].toInteger(-1)==0;
        const auto result=message["repair"].toObject();
        const bool received=phase_==Translating && status=="REPAIR_RECEIVED"
            && result["status"]==status && message["provider_attempts"].toInteger(-1)==1
            && result["provider_attempts"].toInteger(-1)==1 && result["automatic_retry"]==QJsonValue(false)
            && result["preview"].isObject();
        const bool held=phase_==Translating && status=="REPAIR_HELD" && message["provider_attempts"].toInteger(-1)==1;
        if (!cancelled && !received && !held) return fail();
        phase_=Finished;
        terminalStatus_=status;
        confirmed_=cancelled || received;
        cancelled_=cancelled;
        return NoReply;
    }
    const bool complete=status=="BATCH_COMPLETED" && done==total() && phase_==Ready;
    const bool cancel=status=="BATCH_CANCELLED" && phase_==Stopped && done<total();
    const bool held=status=="BATCH_HELD" && phase_!=Stopped && done<total()
        && (!recovery_ || phase_==Ready);
    const bool pending=recovery_ && status=="BATCH_RECOVERY_PENDING" && phase_==Ready && done<total();
    if (!complete && !cancel && !held && !pending) return fail();
    done_=static_cast<int>(done);
    phase_=Finished;
    terminalStatus_=status;
    confirmed_=complete || cancel || (recovery_ && (held || pending));
    cancelled_=cancel;
    return NoReply;
}

BatchProtocol::Reply BatchProtocol::accept(const QJsonObject &message,bool stop) {
    const auto stage=message["event"].toString();
    const auto done=message["done"].toInteger(-1);
    if (phase_==Broken || phase_==Finished || message["total"].toInteger(-1)!=total()
        || done<0 || done>total()) return fail();
    if (stage=="finished") return terminal(message);
    if (phase_==Stopped) return fail();
    if (repair_) {
        if (stage!="repair" || phase_!=Ready || done!=done_ || done>=total()) return fail();
        return acknowledge(stop,Translating);
    }
    if (recovery_ && stage!="commit" && stage!="chapter_saved") return fail();
    if (stage=="translate") return translate(static_cast<int>(done),stop);
    if (stage=="wave_joined") return joined(message,static_cast<int>(done));
    if (stage=="commit") return commit(static_cast<int>(done),stop);
    if (stage=="chapter_saved") return savedChapter(message,static_cast<int>(done));
    return fail();
}

bool BatchProtocol::confirmed() const { return phase_==Finished && confirmed_; }
bool BatchProtocol::cancelled() const { return confirmed() && cancelled_; }
