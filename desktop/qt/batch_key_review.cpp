//! Native read-only settings for a proposed Gemini batch.
#include "window.h"
#include "project_card.h"
#include "card_quality.h"
#include <QCheckBox>
#include <QComboBox>
#include <QCryptographicHash>
#include <QDialog>
#include <QDialogButtonBox>
#include <QDir>
#include <QDoubleSpinBox>
#include <QFileInfo>
#include <QFormLayout>
#include <QJsonDocument>
#include <QLabel>
#include <QListWidget>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QRegularExpression>
#include <QSpinBox>
#include <algorithm>

namespace {
QJsonObject query(const QString &program,const QStringList &args,const QJsonDocument &input) {
    QProcess reader;
    reader.start(program,args);
    if (!reader.waitForStarted(2000)) return {};
    const auto bytes=input.toJson(QJsonDocument::Compact);
    if (reader.write(bytes)!=bytes.size()) { reader.kill(); reader.waitForFinished(2000); return {}; }
    reader.closeWriteChannel();
    if (!reader.waitForFinished(8000)) { reader.kill(); reader.waitForFinished(2000); return {}; }
    if (reader.exitStatus()!=QProcess::NormalExit || reader.exitCode()!=0) return {};
    const auto output=reader.readAllStandardOutput();
    if (output.size()>512*1024) return {};
    const auto result=QJsonDocument::fromJson(output).object();
    return result["production_authority"]==QJsonValue(false)?result:QJsonObject{};
}

QJsonArray chapterIds(const QJsonArray &rows) {
    QList<qint64> ids;
    for (const auto &value:rows) ids.append(value.toObject()["chapter_index"].toInteger());
    std::sort(ids.begin(),ids.end());
    QJsonArray result;
    for (const auto id:ids) result.append(id);
    return result;
}

void fillKeys(QListWidget &list,const QJsonArray &keys,const QString &model) {
    list.clear();
    const QRegularExpression hash("^[0-9a-f]{64}$");
    for (const auto &entry:keys) {
        const auto key=entry.toObject();
        const auto id=key["key_sha256"].toString();
        const auto budget=key["models"].toObject()[model].toObject();
        if (!hash.match(id).hasMatch() || budget.isEmpty()) continue;
        const auto remaining=budget["remaining"];
        const bool eligible=budget["eligible"]==QJsonValue(true) && budget["history_pending"]==QJsonValue(false)
            && remaining.isDouble() && remaining.toInteger()>0 && key["auth"]!="rejected";
        const auto quota=remaining.isDouble()?QString::number(remaining.toInteger()):"неизвестно";
        auto *item=new QListWidgetItem(QString("%1 · остаток: %2%3")
            .arg(id.right(8),quota,eligible?"":" · недоступен"),&list);
        item->setData(Qt::UserRole,id);
        item->setFlags(eligible?Qt::ItemFlags(Qt::ItemIsEnabled|Qt::ItemIsUserCheckable):
            Qt::ItemFlags(Qt::NoItemFlags));
        if (eligible) item->setCheckState(Qt::Unchecked);
    }
}

QJsonArray selectedKeys(const QListWidget &list) {
    QJsonArray result;
    for (int i=0;i<list.count();++i) {
        const auto *item=list.item(i);
        if (item->flags().testFlag(Qt::ItemIsEnabled) && item->checkState()==Qt::Checked)
            result.append(item->data(Qt::UserRole).toString());
    }
    return result;
}

QString renderPlan(const QJsonObject &plan) {
    QString text=QString("Распределено: %1 из %2\nОдновременных исполнителей: %3\n")
        .arg(plan["assigned"].toInteger()).arg(plan["total"].toInteger()).arg(plan["estimated_peak_workers"].toInteger());
    for (const auto &wave:plan["waves"].toArray()) {
        const auto row=wave.toObject();
        text+=QString("\nПакет %1:\n").arg(row["wave"].toInteger());
        for (const auto &value:row["assignments"].toArray()) {
            const auto job=value.toObject();
            text+=QString("Глава %1 → ключ %2\n").arg(job["chapter_index"].toInteger())
                .arg(job["key_sha256"].toString().right(8));
        }
    }
    QStringList pending;
    for (const auto &chapter:plan["pending"].toArray()) pending<<QString::number(chapter.toInteger());
    if (!pending.isEmpty()) text+="\nОжидают квоты: "+pending.join(", ");
    return text;
}

bool showDraft(QPlainTextEdit &result,const QJsonObject &review,const QJsonArray &chapters) {
    if (review["reservation"]!=QJsonValue(false)) return false;
    const auto plan=review["plan"].toObject();
    if (plan["total"].toInteger()!=chapters.size()) return false;
    if (review["status"]=="LOCAL_BATCH_DRAFT_BLOCKED") {
        result.setPlainText("HOLD: нет подтверждённой локальной ёмкости для всего пакета.\n"+renderPlan(plan));
        return true;
    }
    const auto bytes=review["draft_json"].toString().toUtf8();
    const auto sha=QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
    const auto draft=QJsonDocument::fromJson(bytes).object();
    const auto rows=draft["chapters"].toArray();
    const auto details=review["chapter_details"].toArray();
    if (review["status"]!="LOCAL_BATCH_DRAFT_REVIEW" || review["draft_sha256"]!=sha
        || draft["consent"]!="NOT_APPROVED_FOR_SEND" || rows.size()!=chapters.size()
        || details.size()!=rows.size() || plan["assigned"].toInteger()!=chapters.size()) return false;
    QString summary=renderPlan(plan);
    for (qsizetype i=0;i<rows.size();++i) {
        const auto row=rows[i].toObject(),detail=details[i].toObject();
        if (row["chapter_index"]!=chapters[i] || detail["chapter_index"]!=chapters[i]) return false;
        summary+=QString("\nГлава %1: %2 — %3 символов; терминов: %4")
            .arg(row["chapter_index"].toInteger()).arg(detail["title"].toString())
            .arg(detail["source_chars"].toInteger()).arg(detail["glossary"].toObject()["terms"].toInteger());
    }
    result.setProperty("draft_sha256",sha);
    result.setProperty("draft_json",QString::fromUtf8(bytes));
    result.setPlainText("ЧЕРНОВИК — ОТПРАВКА НЕ РАЗРЕШЕНА\nSHA-256: "+sha+"\n"+summary
        +"\n\nТочное задание:\n"+QString::fromUtf8(QJsonDocument(draft).toJson(QJsonDocument::Indented)));
    return true;
}

QByteArray showReview(const QString &program,const QStringList &scope,const QJsonArray &chapters,
                      const QJsonArray &keys,QWidget *parent,bool permitLive,bool liveMode) {
    QByteArray approved;
    QDialog dialog(parent);
    dialog.setObjectName("batch_key_review");
    dialog.setWindowTitle("Перевод Gemini — модель, ключи и задание");
    dialog.resize(720,740);
    auto *layout=new QFormLayout(&dialog);
    auto *note=new QLabel("Только расчёт по локальной истории RPD. Один основной запрос на главу; "
        "доперевод, серверные и общие лимиты Google не учтены. Запросы Gemini не выполняются.");
    note->setWordWrap(true);
    layout->addRow(note);
    if (liveMode && !permitLive) {
        auto *retained=new QLabel("Сохранённое задание уже существует. Новая отправка заблокирована; доступен только просмотр квот.");
        retained->setWordWrap(true);
        layout->addRow(retained);
    }
    auto *models=new QComboBox;
    models->setObjectName("batch_review_model");
    QStringList ids;
    for (const auto &entry:keys) ids.append(entry.toObject()["models"].toObject().keys());
    ids.removeDuplicates();
    ids.sort();
    for (const auto &id:ids) models->addItem(id,id);
    layout->addRow("Модель",models);
    auto *list=new QListWidget;
    list->setObjectName("batch_review_keys");
    layout->addRow("Выбранные ключи",list);
    auto *workers=new QSpinBox;
    workers->setObjectName("batch_review_workers");
    workers->setRange(1,8);
    layout->addRow("Исполнителей",workers);
    auto *calculate=new QPushButton("Рассчитать");
    calculate->setObjectName("batch_review_calculate");
    layout->addRow(calculate);
    auto *prompt=new QPlainTextEdit;
    prompt->setObjectName("batch_review_prompt");
    prompt->setPlaceholderText("Укажите промпт перевода для всего пакета");
    prompt->setMaximumHeight(100);
    layout->addRow("Промпт",prompt);
    auto *stream=new QCheckBox("Потоковый ответ");
    stream->setObjectName("batch_review_stream");
    stream->setChecked(true);
    layout->addRow(stream);
    auto *overrideTemperature=new QCheckBox("Температура (если модель поддерживает)");
    auto *temperature=new QDoubleSpinBox;
    temperature->setRange(0.0,2.0);
    temperature->setValue(0.2);
    temperature->setEnabled(false);
    layout->addRow(overrideTemperature,temperature);
    auto *draftButton=new QPushButton("Сформировать черновик");
    draftButton->setObjectName("batch_review_draft");
    layout->addRow(draftButton);
    auto *approveButton=new QPushButton("Утвердить задание Gemini");
    approveButton->setObjectName("batch_review_approve");
    approveButton->setVisible(permitLive);
    approveButton->setEnabled(false);
    layout->addRow(approveButton);
    auto *result=new QPlainTextEdit;
    result->setObjectName("batch_review_result");
    result->setReadOnly(true);
    layout->addRow(result);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Close);
    layout->addRow(buttons);
    const auto selection=[&]{
        return QJsonObject{{"model_id",models->currentData().toString()},{"chapters",chapters},
            {"selected_keys",selectedKeys(*list)},{"max_workers",workers->value()}};
    };
    const auto invalidate=[&]{
        result->clear();
        approveButton->setEnabled(false);
        result->setProperty("draft_sha256",QString());
        result->setProperty("draft_json",QString());
        result->setProperty("assigned",-1);
        result->setProperty("peak",-1);
        const bool available=!models->currentData().toString().isEmpty() && !selectedKeys(*list).isEmpty();
        calculate->setEnabled(available);
        const auto text=prompt->toPlainText();
        draftButton->setEnabled(available && !text.trimmed().isEmpty() && text.toUtf8().size()<=32768);
    };
    QObject::connect(prompt,&QPlainTextEdit::textChanged,&dialog,invalidate);
    QObject::connect(stream,&QCheckBox::toggled,&dialog,invalidate);
    QObject::connect(overrideTemperature,&QCheckBox::toggled,&dialog,[&](bool checked){
        temperature->setEnabled(checked);
        invalidate();
    });
    QObject::connect(temperature,&QDoubleSpinBox::valueChanged,&dialog,invalidate);
    QObject::connect(list,&QListWidget::itemChanged,&dialog,invalidate);
    QObject::connect(workers,&QSpinBox::valueChanged,&dialog,invalidate);
    QObject::connect(models,&QComboBox::currentIndexChanged,&dialog,[&]{
        fillKeys(*list,keys,models->currentData().toString());
        invalidate();
    });
    QObject::connect(calculate,&QPushButton::clicked,&dialog,[&]{
        invalidate();
        const auto input=selection();
        auto args=scope;
        args.prepend("--disposable-batch-key-review");
        const auto plan=query(program,args,QJsonDocument(input));
        if (plan["status"]!="LOCAL_BATCH_KEY_REVIEW" || plan["reservation"]!=QJsonValue(false)
            || plan["model_id"]!=models->currentData().toString()
            || plan["total"].toInteger()!=chapters.size()) {
            result->setPlainText("HOLD: не удалось подтвердить актуальный план");
            return;
        }
        result->setProperty("assigned",plan["assigned"].toInt(-1));
        result->setProperty("peak",plan["estimated_peak_workers"].toInt(-1));
        result->setPlainText(renderPlan(plan));
    });
    const auto freshDraft=[&]{
        QJsonObject input{{"selection",selection()},{"stream",stream->isChecked()},
            {"custom_prompt",prompt->toPlainText()}};
        if (overrideTemperature->isChecked()) input["temperature_override"]=temperature->value();
        auto args=scope;
        args.prepend("--disposable-batch-draft-review");
        return query(program,args,QJsonDocument(input));
    };
    QObject::connect(draftButton,&QPushButton::clicked,&dialog,[&]{
        invalidate();
        const auto review=freshDraft();
        if (!showDraft(*result,review,chapters))
            result->setPlainText("HOLD: не удалось подтвердить черновик");
        approveButton->setEnabled(permitLive && !result->property("draft_json").toString().isEmpty());
    });
    QObject::connect(approveButton,&QPushButton::clicked,&dialog,[&]{
        if (!permitLive || !approveButton->isEnabled()) return;
        const auto reviewed=result->property("draft_json").toString();
        const auto fresh=freshDraft();
        if (reviewed.isEmpty() || fresh["draft_json"].toString()!=reviewed
            || !showDraft(*result,fresh,chapters)) {
            invalidate();
            result->setPlainText("HOLD: задание изменилось. Сформируйте новый черновик.");
            return;
        }
        auto manifest=QJsonDocument::fromJson(reviewed.toUtf8()).object();
        manifest["consent"]="SEND_SELECTED_BATCH_TO_GEMINI_ONCE";
        const auto bytes=QJsonDocument(manifest).toJson(QJsonDocument::Compact);
        const auto sha=QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
        QMessageBox consent(QMessageBox::Warning,"Утверждение пакета Gemini",
            QString("Модель: %1\nГлав: %2\nОсновных запросов: не более %2\n"
                "Текст выбранных глав и применимый глоссарий будут переданы Gemini. "
                "Запросы расходуют квоту и могут быть платными. Автоматический повтор запрещён.\n"
                "SHA-256 утверждаемого задания: %3")
                .arg(manifest["model_id"].toString()).arg(chapters.size()).arg(sha),
            QMessageBox::Yes|QMessageBox::No,&dialog);
        consent.setObjectName("batch_live_consent");
        consent.setTextFormat(Qt::PlainText);
        consent.setDefaultButton(QMessageBox::No);
        consent.setEscapeButton(QMessageBox::No);
        consent.setDetailedText(QString::fromUtf8(QJsonDocument(manifest).toJson(QJsonDocument::Indented)));
        if (consent.exec()!=QMessageBox::Yes) return;
        approved=bytes;
        dialog.accept();
    });
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    fillKeys(*list,keys,models->currentData().toString());
    invalidate();
    dialog.exec();
    return approved;
}
}

bool Window::batchReviewAvailable(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source) const {
    if (!batchMode() || !collectionIdle() || !loaded() || fixtureMode_ || account<=0 || project<=0
        || source<=0 || chapters.isEmpty() || chapters.size()>32
        || (!liveBatchPilot_ && (batchManifest_["account"].toInteger()!=account
            || batchManifest_["project"].toInteger()!=project || batchManifest_["source"].toInteger()!=source)))
        return false;
    for (const auto &entry:chapters) {
        const auto row=entry.toObject();
        if (row["chapter_index"].toInteger()<=0 || row["project_source_id"].toInteger()!=source
            || row["parse_status"]!="saved" || row["working_text_len"].toInteger()<=0
            || row["translated_text_len"].toInteger()!=0 || !row["publish_status"].toString().isEmpty()) return false;
    }
    return true;
}

bool Window::reviewBatchKeys(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source,QWidget *parent) {
    if (!batchReviewAvailable(chapters,account,project,source)) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QStringList scope{QFileInfo(backend_.arguments().front()).dir().absolutePath(),
        QString::number(account),QString::number(project),QString::number(source)};
    auto args=scope;
    args.prepend("--disposable-batch-key-snapshot");
    const auto ids=chapterIds(chapters);
    const auto review=query(batchExecutor_,args,QJsonDocument(ids));
    if (review["status"]!="LOCAL_KEY_REVIEW") {
        QMessageBox::warning(parent,"Gemini","Не удалось прочитать локальные ключи и квоты. "
            "Нужны сохранённые настройки Gemini и существующий журнал RPD из старого профиля. "
            "Запросы не отправлены.");
        return false;
    }
    const QFileInfo existing(QDir(scope.front()).filePath(".fuul-translation-live-batch.json"));
    const bool permitLive=liveBatchPilot_ && !existing.exists() && !existing.isSymLink();
    const auto approved=showReview(batchExecutor_,scope,ids,review["keys"].toArray(),parent,permitLive,liveBatchPilot_);
    if (approved.isEmpty()) return false;
    if (!batchReviewAvailable(chapters,account,project,source)) return false;
    return startApprovedBatch(approved,account,project,source);
}

void ProjectCard::reviewBatchSelected() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !batchReview_->isEnabled()) return;
    const auto source=selectedSource();
    if (!window->reviewBatchKeys(selectedBatchRows(),account_,project_,source,this)) return;
    if (!window->collectionIdle()) {
        status_->setText("HOLD: результат пакета Gemini не подтверждён; повтор заблокирован");
        updateControls();
        return;
    }
    qualityPages_->invalidate();
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}
