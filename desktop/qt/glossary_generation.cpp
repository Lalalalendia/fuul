#include "project_card.h"
#include "window.h"
#include "card_glossary.h"
#include "glossary_generation_job.h"
#include <QComboBox>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileInfo>
#include <QFormLayout>
#include <QJsonDocument>
#include <QListWidget>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QSpinBox>
#include <QHBoxLayout>
#include <QSignalBlocker>
#include <algorithm>

namespace {
QJsonObject query(const QString &program,QStringList args,const QString &mode,const QJsonObject &input={}) {
    args.prepend(mode);
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    if (!input.isEmpty()) {
        const auto line=QJsonDocument(input).toJson(QJsonDocument::Compact)+'\n';
        if (process.write(line)!=line.size()) { process.kill(); process.waitForFinished(3000); return {}; }
    }
    process.closeWriteChannel();
    if (!process.waitForFinished(20000)) { process.kill(); process.waitForFinished(3000); return {}; }
    const auto bytes=process.readAllStandardOutput();
    if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit || bytes.size()>2*1024*1024) return {};
    const auto object=QJsonDocument::fromJson(bytes).object();
    return object["production_authority"]==false?object:QJsonObject{};
}

void keysFor(QComboBox &list,const QJsonArray &keys,const QString &model) {
    list.clear();
    for (const auto &entry:keys) {
        const auto key=entry.toObject();
        const auto id=key["key_sha256"].toString();
        const auto budget=key["models"].toObject()[model].toObject();
        const auto remaining=budget["remaining"].toInteger(-1);
        if (id.size()!=64 || budget.isEmpty()) continue;
        const bool available=budget["eligible"]==true && budget["history_pending"]==false && remaining>0;
        list.addItem(QString("%1 · %2").arg(id.right(8),available?
            QString("остаток %1").arg(remaining):"нет доступной квоты"),id);
    }
}

QJsonArray selectedChapters(const QListWidget &chapters) {
    QList<qint64> selected;
    for (int i=0;i<chapters.count();++i)
        if (chapters.item(i)->checkState()==Qt::Checked)
            selected.append(chapters.item(i)->data(Qt::UserRole).toLongLong());
    std::sort(selected.begin(),selected.end());
    QJsonArray result;
    for (const auto id:selected) result.append(id);
    return result;
}

QJsonObject review(QWidget *parent,const QString &program,const QStringList &args,
        const QJsonArray &chapters,const QJsonArray &keys,const QJsonArray &initial) {
    QDialog dialog(parent);
    dialog.setObjectName("glossary_generation_review");
    dialog.setWindowTitle("Генерация глоссария — выбор глав");
    dialog.resize(720,650);
    QFormLayout form(&dialog);
    auto *note=new QLabel("Выберите до 10 сохранённых глав одного источника (до 120 000 байт). "
        "Сначала извлекаются термины с доказательствами в оригинале, затем уточняется перевод. "
        "Существующие термины не заменяются; результат нужно сохранить вручную.");
    note->setWordWrap(true);
    form.addRow(note);
    auto *list=new QListWidget;
    list->setObjectName("glossary_generation_chapters");
    for (const auto &entry:chapters) {
        const auto row=entry.toObject();
        const auto index=row["chapter_index"].toInteger();
        if (index<=0 || row["parse_status"]!="saved") continue;
        auto *item=new QListWidgetItem(QString("%1 · %2").arg(index).arg(row["chapter_title"].toString()),list);
        item->setData(Qt::UserRole,index);
        item->setFlags(Qt::ItemIsEnabled|Qt::ItemIsUserCheckable);
        item->setCheckState(initial.size()<=10 && initial.contains(QJsonValue(index))?Qt::Checked:Qt::Unchecked);
    }
    form.addRow("Главы:",list);
    auto *selectionActions=new QHBoxLayout;
    auto *latest=new QPushButton("Последние 10 сохранённых");
    latest->setObjectName("glossary_generation_latest");
    auto *clear=new QPushButton("Снять выбор");
    clear->setObjectName("glossary_generation_clear");
    auto *selectionCount=new QLabel;
    selectionCount->setObjectName("glossary_generation_selection_count");
    selectionActions->addWidget(latest);
    selectionActions->addWidget(clear);
    selectionActions->addWidget(selectionCount,1);
    form.addRow(selectionActions);
    auto *coverageNote=new QLabel("Последние главы выбираются по номеру, а не по истории генерации. Проверьте выбор перед отправкой.");
    coverageNote->setWordWrap(true);
    form.addRow(coverageNote);
    auto *model=new QComboBox;
    model->setObjectName("glossary_generation_model");
    QStringList models;
    for (const auto &entry:keys) models+=entry.toObject()["models"].toObject().keys();
    models.removeDuplicates();
    models.sort();
    model->addItems(models);
    form.addRow("Модель:",model);
    auto *key=new QComboBox;
    key->setObjectName("glossary_generation_key");
    keysFor(*key,keys,model->currentText());
    form.addRow("Ключ:",key);
    auto *cap=new QSpinBox;
    cap->setObjectName("glossary_generation_cap");
    cap->setRange(1,8);
    cap->setValue(3);
    form.addRow("Лимит новых запросов:",cap);
    auto *draft=new QPushButton("Проверить задание");
    draft->setObjectName("glossary_generation_draft");
    auto *approve=new QPushButton("Утвердить задание");
    approve->setObjectName("glossary_generation_approve");
    approve->setEnabled(false);
    auto *details=new QPlainTextEdit;
    details->setObjectName("glossary_generation_details");
    details->setReadOnly(true);
    form.addRow(draft);
    form.addRow(details);
    form.addRow(approve);
    auto *close=new QDialogButtonBox(QDialogButtonBox::Cancel);
    form.addRow(close);
    QJsonObject approved,plan;
    const auto selection=[&]{
        return QJsonObject{{"chapters",selectedChapters(*list)},{"model_id",model->currentText()},
            {"key_sha256",key->currentData().toString()},{"max_requests",cap->value()}};
    };
    const auto invalidate=[&]{
        plan={};
        approve->setEnabled(false);
        details->clear();
        const auto count=selectedChapters(*list).size();
        selectionCount->setText(QString("Выбрано: %1 / 10").arg(count));
        draft->setEnabled(count>=1 && count<=10 && key->currentData().toString().size()==64
                          && !model->currentText().isEmpty());
    };
    const auto selectLatest=[&](bool select) {
        {
            const QSignalBlocker blocker(list);
            QList<QListWidgetItem*> items;
            for (int i=0;i<list->count();++i) {
                list->item(i)->setCheckState(Qt::Unchecked);
                items.append(list->item(i));
            }
            if (select) {
                std::sort(items.begin(),items.end(),[](auto *a,auto *b){
                    return a->data(Qt::UserRole).toLongLong()>b->data(Qt::UserRole).toLongLong();
                });
                for (int i=0;i<qMin(10,int(items.size()));++i)
                    items[i]->setCheckState(Qt::Checked);
            }
        }
        invalidate();
    };
    QObject::connect(latest,&QPushButton::clicked,&dialog,[&]{selectLatest(true);});
    QObject::connect(clear,&QPushButton::clicked,&dialog,[&]{selectLatest(false);});
    QObject::connect(list,&QListWidget::itemChanged,&dialog,invalidate);
    QObject::connect(cap,&QSpinBox::valueChanged,&dialog,invalidate);
    QObject::connect(key,&QComboBox::currentIndexChanged,&dialog,invalidate);
    QObject::connect(model,&QComboBox::currentIndexChanged,&dialog,[&]{
        keysFor(*key,keys,model->currentText());
        invalidate();
    });
    QObject::connect(draft,&QPushButton::clicked,&dialog,[&]{
        invalidate();
        const auto input=selection();
        const auto result=query(program,args,"--disposable-glossary-draft",input);
        const auto state=result["state"].toObject();
        const auto candidate=result["plan"].toObject();
        const auto identity=candidate["identity"].toObject();
        if (result["status"]!="GLOSSARY_DRAFT" || candidate["selection"].toObject()!=input
            || candidate["job_id"].toString().size()!=64 || identity["chapters"].toArray().size()!=input["chapters"].toArray().size()) {
            details->setPlainText("HOLD: не удалось подтвердить точную выборку.");
            return;
        }
        const auto status=state["status"].toString();
        if (status=="HOLD") {
            details->setPlainText("HOLD: предыдущая отправка не подтверждена. Повтор запрещён.");
            return;
        }
        if (status!="READY" && result["remaining"].toInteger(-1)<=0) {
            details->setPlainText("Нет подтверждённого остатка квоты выбранного ключа.");
            return;
        }
        QString text=QString("Состояние: %1\nПодтверждённых запросов ранее: %2\nНовых запросов не более: %3\n")
            .arg(status).arg(state["settled"].toInteger()).arg(cap->value());
        for (const auto &entry:identity["chapters"].toArray()) {
            const auto row=entry.toObject();
            text+=QString("Глава %1 · %2 · %3 символов\n")
                .arg(row["chapter_index"].toInteger()).arg(row["title"].toString()).arg(row["source_chars"].toInteger());
        }
        details->setPlainText(text+"\nИдентификатор задания: "+candidate["job_id"].toString());
        plan=candidate;
        approve->setEnabled(true);
    });
    QObject::connect(approve,&QPushButton::clicked,&dialog,[&]{
        if (plan.isEmpty() || plan["selection"].toObject()!=selection()) return;
        QMessageBox consent(QMessageBox::Warning,"Утверждение генерации",
            QString("Модель: %1\nГлав: %2\nЛимит новых запросов: %3\n"
                "Gemini получит текст выбранных глав и контекст глоссария. "
                "Запросы расходуют квоту и могут быть платными. "
                "Каждая отправка дополнительно подтверждается в окне задания.")
                .arg(model->currentText()).arg(selectedChapters(*list).size()).arg(cap->value()),
            QMessageBox::Yes|QMessageBox::No,&dialog);
        consent.setObjectName("glossary_generation_consent");
        consent.setDefaultButton(QMessageBox::No);
        if (consent.exec()!=QMessageBox::Yes) return;
        approved=plan;
        dialog.accept();
    });
    QObject::connect(close,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    invalidate();
    return dialog.exec()==QDialog::Accepted?approved:QJsonObject{};
}
}

void ProjectCard::generateGlossary() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !loaded_ || !sourceLoaded_ || failed_ || controlPending_ || selectedSource()<=0) {
        QMessageBox::information(this,"Глоссарий","Выберите источник с сохранёнными главами.");
        return;
    }
    QJsonArray initial;
    for (const auto &item:toc_->selectionModel()->selectedRows(0)) {
        const auto row=item.row();
        if (row<0 || row>=chapterRows_.size()) continue;
        const auto chapter=chapterRows_[row].toObject();
        const auto index=chapter["chapter_index"].toInteger();
        if (index>0 && chapter["parse_status"]=="saved" && !initial.contains(QJsonValue(index)))
            initial.append(index);
    }
    const auto result=window->generateGlossary(account_,project_,selectedSource(),chapterRows_,this,initial);
    if (result["status"]=="GLOSSARY_READY") glossary_->stageGenerated(result["terms"].toArray());
    updateControls();
}

QJsonObject Window::generateGlossary(qint64 account,qint64 project,qint64 source,const QJsonArray &chapters,QWidget *parent,
                                     const QJsonArray &initial) {
    if (!workspaceRegistry_ || !managedProfile_ || !liveBatchPilot_ || !batchMode()
        || !fixtureWritable() || !loaded() || account<=0 || project<=0 || source<=0) return {};
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return {};
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList args{root.absolutePath(),QString::number(account),QString::number(project),QString::number(source)};
    const auto options=query(batchExecutor_,args,"--disposable-glossary-options");
    if (options["status"]!="LOCAL_KEY_REVIEW" || options["keys"].toArray().isEmpty()) {
        QMessageBox::information(parent,"Глоссарий","Настройте ключи Gemini и журнал RPD перед генерацией.");
        return {};
    }
    const auto plan=review(parent,batchExecutor_,args,chapters,options["keys"].toArray(),initial);
    if (plan.isEmpty() || !collectionIdle()) return {};
    auto events=args;
    events.prepend("--disposable-glossary-events");
    GlossaryGenerationJob job(batchExecutor_,events,plan,parent);
    job.setTaskObserver(translationTaskObserver(account,project,source));
    collectionJob_=&job;
    collectionActive_=true;
    job.start();
    job.exec();
    collectionActive_=false;
    collectionUncertain_=!job.confirmed();
    collectionJob_.clear();
    return job.confirmed()?job.receipt():QJsonObject{};
}
