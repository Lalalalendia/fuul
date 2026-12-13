#include "publication_dialog.h"
#include "owned_read_process.h"
#include <QCheckBox>
#include <QComboBox>
#include <QDoubleSpinBox>
#include <QFormLayout>
#include <QJsonDocument>
#include <QLabel>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QRegularExpression>
#include <QSet>
#include <QVBoxLayout>

PublicationDialog::PublicationDialog(const QString &backend,const QString &database,qint64 account,
    qint64 project,qint64 source,const QJsonArray &indexes,QWidget *parent)
    : QDialog(parent),backend_(backend),database_(database),account_(account),project_(project),
      source_(source),indexes_(indexes) {
    setObjectName("publication_review");
    setWindowTitle("Rulate — проверка плана выкладки");
    setModal(true);
    resize(680,500);
    auto *root=new QVBoxLayout(this);
    auto *form=new QFormLayout;
    paid_=new QCheckBox("На подписку");
    paid_->setObjectName("publication_paid");
    paid_->setChecked(true);
    delayed_=new QCheckBox("Отложенная");
    delayed_->setChecked(true);
    gaps_=new QCheckBox("Явно разрешить пропуски глав");
    gaps_->setObjectName("publication_gaps");
    timing_=new QComboBox;
    timing_->addItems({"Пауза между главами","Равномерно за период"});
    seconds_=new QDoubleSpinBox;
    seconds_->setRange(0,31536000);
    seconds_->setDecimals(1);
    seconds_->setValue(0.5);
    seconds_->setSuffix(" с");
    form->addRow("Выбрано глав:",new QLabel(QString::number(indexes_.size())));
    form->addRow(paid_);
    form->addRow(delayed_);
    form->addRow(gaps_);
    form->addRow(timing_,seconds_);
    root->addLayout(form);
    preview_=new QPushButton("Проверить");
    preview_->setObjectName("publication_check");
    root->addWidget(preview_);
    status_=new QLabel;
    status_->setObjectName("publication_status");
    status_->setTextFormat(Qt::PlainText);
    status_->setWordWrap(true);
    root->addWidget(status_);
    summary_=new QPlainTextEdit;
    summary_->setReadOnly(true);
    summary_->setObjectName("publication_summary");
    root->addWidget(summary_,1);
    auto *close=new QPushButton("Закрыть");
    close->setObjectName("publication_close");
    root->addWidget(close);
    connect(close,&QPushButton::clicked,this,&QDialog::reject);
    for (auto *option:{paid_,delayed_,gaps_})
        connect(option,&QCheckBox::toggled,this,&PublicationDialog::invalidate);
    connect(timing_,&QComboBox::currentIndexChanged,this,&PublicationDialog::invalidate);
    connect(seconds_,&QDoubleSpinBox::valueChanged,this,&PublicationDialog::invalidate);
    connect(preview_,&QPushButton::clicked,this,&PublicationDialog::request);
    timeout_.setSingleShot(true);
    connect(&timeout_,&QTimer::timeout,this,&PublicationDialog::fail);
    invalidate();
}

PublicationDialog::~PublicationDialog() {
    timeout_.stop();
    if (process_) {
        disconnect(process_,nullptr,this,nullptr);
        if (process_->state()!=QProcess::NotRunning) {
            process_->kill(); // query-only, no writer or remote process
            process_->waitForFinished(2000);
        }
    }
}

void PublicationDialog::invalidate() {
    if (process_) return;
    summary_->clear();
    status_->setText("План не проверен. Отправка на сайт в этом окне недоступна.");
}

void PublicationDialog::setOptionsEnabled(bool enabled) {
    for (auto *option:{paid_,delayed_,gaps_}) option->setEnabled(enabled);
    timing_->setEnabled(enabled);
    seconds_->setEnabled(enabled);
    preview_->setEnabled(enabled);
}

void PublicationDialog::request() {
    if (process_) return;
    invalidate();
    QJsonArray chapters;
    for (const auto &index:indexes_)
        chapters.append(QJsonObject{{"index",index},{"paid",paid_->isChecked()},
                                    {"delayed",delayed_->isChecked()}});
    requested_={{"account",account_},{"project",project_},{"source",source_},
        {"chapters",chapters},{"allow_gaps",gaps_->isChecked()},
        {"delay_seconds",timing_->currentIndex()==0?seconds_->value():0.0},
        {"spread_seconds",timing_->currentIndex()==1?seconds_->value():0.0}};
    bytes_.clear();
    setOptionsEnabled(false);
    status_->setText("Проверка локальных данных…");
    auto *proc=new OwnedReadProcess(this);
    process_=proc;
    proc->setProgram(backend_);
    proc->setArguments({"--card-publication",database_,QString::number(account_),
                        QString::number(project_),QString::number(source_)});
    connect(proc,&QProcess::started,this,[this,proc]{
        if (proc!=process_) return;
        const auto payload=QJsonDocument(requested_).toJson(QJsonDocument::Compact);
        if (proc->write(payload)!=payload.size()) { fail(); return; }
        proc->closeWriteChannel();
    });
    connect(proc,&QProcess::readyReadStandardError,this,[proc]{proc->readAllStandardError();});
    connect(proc,&QProcess::readyReadStandardOutput,this,[this,proc]{
        if (proc!=process_) return;
        bytes_+=proc->readAllStandardOutput();
        if (bytes_.size()>1024*1024) fail();
    });
    connect(proc,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,&PublicationDialog::complete);
    connect(proc,&QProcess::errorOccurred,this,[this](QProcess::ProcessError){fail();});
    timeout_.start(15000);
    proc->start();
}

void PublicationDialog::fail() {
    timeout_.stop();
    if (!process_) return;
    auto *proc=process_;
    process_=nullptr;
    disconnect(proc,nullptr,this,nullptr);
    if (proc->state()!=QProcess::NotRunning) {
        proc->kill();
        proc->waitForFinished(2000);
    }
    proc->deleteLater();
    bytes_.clear();
    summary_->clear();
    status_->setText("Проверка не подтверждена. Никаких действий на сайте не выполнено.");
    setOptionsEnabled(true);
}

void PublicationDialog::complete() {
    if (!process_) return;
    timeout_.stop();
    bytes_+=process_->readAllStandardOutput();
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(bytes_,&error);
    if (process_->exitCode()!=0 || process_->exitStatus()!=QProcess::NormalExit ||
        bytes_.size()>1024*1024 || error.error!=QJsonParseError::NoError ||
        !doc.isObject() || !validSummary(doc.object())) { fail(); return; }
    process_->deleteLater();
    process_=nullptr;
    bytes_.clear();
    render(doc.object());
    setOptionsEnabled(true);
}

bool PublicationDialog::validSummary(const QJsonObject &review) const {
    const auto summary=review["summary"].toObject();
    if (!review["ready"].isBool() ||
        !QRegularExpression("^[0-9a-f]{64}$").match(review["fingerprint"].toString()).hasMatch() ||
        summary["site"]!="rulate" || summary["account"].toInteger()!=account_ ||
        summary["project"].toInteger()!=project_ || summary["source"].toInteger()!=source_ ||
        summary["book"].toInteger()<=0 || summary["site_user"].toInteger()<=0 ||
        summary["allow_gaps"]!=requested_["allow_gaps"] ||
        summary["delay_seconds"]!=requested_["delay_seconds"] ||
        summary["spread_seconds"]!=requested_["spread_seconds"] ||
        !summary["items"].isArray() || !summary["skipped"].isArray() || !summary["gaps"].isArray())
        return false;
    QSet<qint64> remaining;
    for (const auto &index:indexes_) remaining.insert(index.toInteger());
    const auto items=summary["items"].toArray(), skipped=summary["skipped"].toArray();
    qint64 previous=0;
    for (const auto &value:items) {
        const auto item=value.toObject();
        const auto index=item["index"].toInteger();
        if (index<=previous || !remaining.remove(index) || item["paid"]!=QJsonValue(paid_->isChecked()) ||
            item["delayed"]!=QJsonValue(delayed_->isChecked()) || item["body_chars"].toInteger()<=0 ||
            !QRegularExpression("^[0-9a-f]{64}$").match(item["html_sha256"].toString()).hasMatch())
            return false;
        previous=index;
    }
    for (const auto &value:skipped)
        if (!remaining.remove(value.toObject()["chapter_index"].toInteger())) return false;
    const bool ready=!items.isEmpty() && skipped.isEmpty() &&
        (gaps_->isChecked() || summary["gaps"].toArray().isEmpty());
    return remaining.isEmpty() && ready==review["ready"].toBool();
}

void PublicationDialog::render(const QJsonObject &review) {
    const auto summary=review["summary"].toObject();
    const auto items=summary["items"].toArray(), gaps=summary["gaps"].toArray(), skipped=summary["skipped"].toArray();
    QStringList lines{QString("Книга Rulate #%1; аккаунт #%2; пользователь #%3")
        .arg(summary["book"].toInteger()).arg(account_).arg(summary["site_user"].toInteger()),
        QString("Готовых глав: %1; пропуски: %2; не готовы: %3").arg(items.size()).arg(gaps.size()).arg(skipped.size())};
    for (const auto &value:items) {
        const auto item=value.toObject();
        lines<<QString("#%1 — %2 | %3 | %4 | %5 симв.")
            .arg(item["index"].toInteger()).arg(item["title"].toString().left(300))
            .arg(item["paid"].toBool()?"Подписка":"Бесплатно")
            .arg(item["delayed"].toBool()?"Отложенная":"Без отложки").arg(item["body_chars"].toInteger());
    }
    for (const auto &value:gaps) {
        const auto gap=value.toObject();
        lines<<QString("Пропуск #%1: %2").arg(gap["chapter_index"].toInteger()).arg(gap["reason"].toString().left(300));
    }
    for (const auto &value:skipped) {
        const auto item=value.toObject();
        lines<<QString("Не готова #%1: %2").arg(item["chapter_index"].toInteger()).arg(item["reason"].toString().left(300));
    }
    lines<<"Отпечаток плана: "+review["fingerprint"].toString();
    summary_->setPlainText(lines.join('\n'));
    status_->setText(review["ready"].toBool()?"План проверен. Отправка на сайт недоступна.":
        "План заблокирован. Проверьте пропуски и неготовые главы.");
}
