//! Queue preparation delegates to existing reviewed provider workers, not to a new sender.
#include "automation_gemini.h"
#include "window.h"
#include "card_glossary.h"
#include <QCloseEvent>
#include <QDialog>
#include <QJsonArray>
#include <QLabel>
#include <QMessageBox>
#include <QPushButton>
#include <QRegularExpression>
#include <QVBoxLayout>

namespace {
bool matching(const QJsonObject &request,const QJsonObject &value) {
    const QRegularExpression hash("^[0-9a-f]{64}$");
    if (value["status"]!="PREPARATION_REVIEW" || value["remote_requests"]!=0
        || !hash.match(request["expected"].toString()).hasMatch()) return false;
    for (const QString &field:QStringList{"run","account","project","source","expected"})
        if (request[field]!=value[field]) return false;
    return value["chapters"].isObject() && value["glossary"].isObject()
        && request["account"].toInteger()>0 && request["project"].toInteger()>0
        && request["source"].toInteger()>0 && request["run"].toInteger()>0;
}

bool glossaryWritable(const QJsonObject &value) {
    const auto glossary=value["glossary"].toObject();
    const QRegularExpression hash("^[0-9a-f]{64}$");
    return glossary["rows"].isArray() && hash.match(glossary["edit_revision"].toString()).hasMatch();
}

class QueueGlossary final : public QDialog {
public:
    QueueGlossary(Window &host,const QJsonObject &request,const QueuePreparationRead &read,
                  const QJsonObject &initial)
        :QDialog(&host),host_(host),request_(request),read_(read),
          owner_(request["account"].toInteger()),project_(request["project"].toInteger()),
          source_(request["source"].toInteger()) {
        setObjectName("native_auto_glossary");
        setWindowTitle("Авторежим — глоссарий первой книги");
        resize(950,620);
        auto *layout=new QVBoxLayout(this);
        auto *note=new QLabel("Генерация использует только главы текущей очереди. "
            "Gemini требует отдельного утверждения и разрешения каждого запроса. "
            "Проверьте новые термины и сохраните их перед переводом.");
        note->setWordWrap(true);
        layout->addWidget(note);
        page_=new GlossaryPage(&host_,owner_,project_,[this]{reload();});
        layout->addWidget(page_,1);
        page_->setSnapshot(initial["glossary"].toObject());
        page_->setGenerationAction([this]{generate();});
        auto *close=new QPushButton("Вернуться в очередь");
        connect(close,&QPushButton::clicked,this,&QueueGlossary::reject);
        layout->addWidget(close);
    }
    void reject() override { if (!working_ && page_->canClose()) QDialog::reject(); }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (working_ || !page_->canClose()) { event->ignore(); return; }
        QDialog::reject();
        event->accept();
    }
private:
    QJsonObject checked() const {
        const auto value=read_();
        return matching(request_,value) && glossaryWritable(value)?value:QJsonObject{};
    }
    void reload() {
        const auto value=checked();
        if (value.isEmpty()) page_->unavailable();
        else page_->setSnapshot(value["glossary"].toObject());
    }
    void generate() {
        if (working_ || !host_.fixtureWritable()) return;
        working_=true;
        const auto before=checked();
        if (before.isEmpty()) {
            working_=false;
            page_->unavailable();
            return;
        }
        page_->setSnapshot(before["glossary"].toObject());
        const auto rows=before["chapters"].toObject()["glossary_chapters"].toArray();
        const auto receipt=host_.generateGlossary(owner_,project_,source_,rows,this);
        if (!host_.collectionIdle()) {
            working_=false;
            QDialog::accept();
            return;
        }
        if (receipt["status"]=="GLOSSARY_READY") {
            const auto after=checked();
            if (after.isEmpty() || after["glossary"].toObject()["edit_revision"]
                    !=before["glossary"].toObject()["edit_revision"]) {
                page_->unavailable();
                QMessageBox::warning(this,"Авторежим","Очередь или глоссарий изменились. "
                    "Ответы сохранены в журнале задания; повторите локальную проверку, не отправку.");
            } else {
                page_->setSnapshot(after["glossary"].toObject());
                page_->stageGenerated(receipt["terms"].toArray());
            }
        }
        working_=false;
    }
    Window &host_;
    const QJsonObject request_;
    const QueuePreparationRead read_;
    const qint64 owner_,project_,source_;
    GlossaryPage *page_=nullptr;
    bool working_=false;
};
}

void runQueuedGemini(Window &host,const QJsonObject &request,const QueuePreparationRead &read) {
    if (!host.fixtureWritable() || !host.loaded() || !host.liveBatchPilot()) return;
    const auto value=read();
    if (!matching(request,value) || !glossaryWritable(value)) {
        QMessageBox::warning(&host,"Авторежим","Очередь или глоссарий не подтверждены. Проверьте локальные данные; запросы не отправлены.");
        return;
    }
    if (request["kind"]=="glossary") {
        QueueGlossary dialog(host,request,read,value);
        dialog.exec();
        return;
    }
    if (request["kind"]!="translation") return;
    const auto chapters=value["chapters"].toObject();
    const auto rows=chapters["translation_chapters"].toArray();
    const auto blocked=chapters["blocked"].toArray();
    const auto owner=request["account"].toInteger(),project=request["project"].toInteger(),
        source=request["source"].toInteger();
    if (rows.isEmpty() || !host.batchReviewAvailable(rows,owner,project,source)) {
        QMessageBox::information(&host,"Авторежим","Нет безопасного начального диапазона для нового перевода. "
            "Существующие или устаревшие переводы требуют ручной сверки; главы не пропускаются.");
        return;
    }
    if (host.batchRecoveryAvailable(owner,project,source)) {
        QMessageBox::information(&host,"Авторежим","У этой книги есть сохранённый пакет Gemini. "
            "Используйте существующее восстановление в карточке перед новым заданием; повтор запрещён.");
        return;
    }
    if (QMessageBox::question(&host,"Подготовка перевода",
        QString("Глав в пакете: %1. Заблокировано после пакета: %2. Терминов в текущем глоссарии: %3. "
                "Перейти к отдельной проверке модели, ключей и квот?")
            .arg(rows.size()).arg(blocked.size()).arg(value["glossary"].toObject()["rows"].toArray().size()),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    // Re-read after the modal confirmation. The existing worker subsequently
    // binds the exact source hashes, reviewed glossary and provider quota.
    const auto fresh=read();
    if (!matching(request,fresh) || fresh!=value) {
        QMessageBox::warning(&host,"Авторежим","Подготовка изменилась; обновите очередь. Запросы не отправлены.");
        return;
    }
    host.reviewBatchKeys(rows,owner,project,source,&host);
}
