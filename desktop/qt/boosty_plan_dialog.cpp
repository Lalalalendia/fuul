#include "boosty_plan_dialog.h"
#include <QComboBox>
#include <QCoreApplication>
#include <QElapsedTimer>
#include <QEventLoop>
#include <QDateTimeEdit>
#include <QDialog>
#include <QFormLayout>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QProcess>
#include <QProgressDialog>
#include <QPushButton>
#include <QRegularExpression>
#include <QSpinBox>
#include <QVBoxLayout>
#include <algorithm>

namespace {
QJsonObject request(const QString &program,QStringList args,const QString &mode,
                    const QJsonObject &body,QWidget *parent) {
    args.prepend(mode);
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    if (!body.isEmpty()) {
        const auto bytes=QJsonDocument(body).toJson(QJsonDocument::Compact)+'\n';
        if (process.write(bytes)!=bytes.size()) { process.kill(); process.waitForFinished(3000); return {}; }
    }
    process.closeWriteChannel();
    const bool saving=mode=="--boosty-plan-save";
    QProgressDialog progress("FUUL: сохранение плана и резервной копии…",QString(),0,0,parent);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::WindowModal);
    progress.setMinimumDuration(0);
    if (saving) progress.show();
    QElapsedTimer clock;
    clock.start();
    while (process.state()!=QProcess::NotRunning && clock.elapsed()<(saving?120000:20000)) {
        process.waitForFinished(100);
        if (saving) QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.state()!=QProcess::NotRunning) {
        // Only a local SQLite transaction is in flight. Its outcome is
        // unknown to the UI; a fresh preview must detect existing rows.
        process.kill();
        process.waitForFinished(3000);
        return {};
    }
    const auto bytes=process.readAllStandardOutput();
    if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit || bytes.size()>1024*1024) return {};
    return QJsonDocument::fromJson(bytes).object();
}

QSpinBox *number(QFormLayout &form,const QString &label,const QString &name,
                 int minimum,int maximum,int value) {
    auto *box=new QSpinBox;
    box->setObjectName(name);
    box->setRange(minimum,maximum);
    box->setValue(value);
    form.addRow(label,box);
    return box;
}

class PlanDialog final : public QDialog {
public:
    PlanDialog(const QString &program,const QStringList &scope,qint64 source,
               const QJsonArray &indexes,const QJsonObject &options,QWidget *parent)
        :QDialog(parent),program_(program),scope_(scope),source_(source),
         options_(options) {
        setObjectName("boosty_plan_dialog");
        setWindowTitle("Boosty — новые части");
        resize(720,680);
        auto *layout=new QVBoxLayout(this);
        auto *note=new QLabel("Выбранный источник: "+QString::number(source_)+
            ". Только готовые переводы без пропусков. Главы не дробятся. "
            "План сохраняется в локальной очереди, ничего не отправляется на сайт.");
        note->setWordWrap(true);
        layout->addWidget(note);
        auto *form=new QFormLayout;
        creator_=new QComboBox;
        creator_->setObjectName("boosty_plan_creator");
        for (const auto &entry:options_["accounts"].toArray()) {
            const auto row=entry.toObject();
            creator_->addItem(row["creator_slug"].toString(),row["id"].toInteger());
        }
        form->addRow("Автор Boosty",creator_);
        access_=new QComboBox;
        access_->setObjectName("boosty_plan_access");
        access_->addItem("Только подписчики","subscribers");
        access_->addItem("Открыт для всех","public");
        form->addRow("Доступ",access_);
        level_=new QComboBox;
        level_->setObjectName("boosty_plan_level");
        form->addRow("Уровень подписки",level_);
        QList<qint64> selected;
        for (const auto &id:indexes)
            if (id.toInteger()>0 && id.toInteger()<=1000000000) selected.append(id.toInteger());
        std::sort(selected.begin(),selected.end());
        const int first=selected.isEmpty()?1:int(selected.front());
        const int last=selected.isEmpty()?first:int(selected.back());
        first_=number(*form,"Первая глава","boosty_plan_first",1,1000000000,first);
        last_=number(*form,"Последняя глава","boosty_plan_last",1,1000000000,last);
        const auto next=options_["next_part"].toInteger(1);
        part_=number(*form,"Номер первой части","boosty_plan_part",1,1000000000,
                     int(std::clamp<qint64>(next,1,1000000000)));
        chars_=number(*form,"Максимум символов на часть","boosty_plan_chars",1,100000,90000);
        count_=number(*form,"Максимум глав на часть","boosty_plan_count",1,256,5);
        date_=new QDateTimeEdit(QDateTime::currentDateTime().addDays(1));
        date_->setObjectName("boosty_plan_date");
        date_->setDisplayFormat("yyyy-MM-dd HH:mm");
        date_->setCalendarPopup(true);
        form->addRow("Первая публикация (местное время)",date_);
        days_=number(*form,"Интервал, дней","boosty_plan_days",1,365,1);
        layout->addLayout(form);
        check_=new QPushButton("Проверить и разбить на части");
        check_->setObjectName("boosty_plan_check");
        check_->setAutoDefault(false);
        layout->addWidget(check_);
        summary_=new QPlainTextEdit;
        summary_->setReadOnly(true);
        summary_->setObjectName("boosty_plan_summary");
        layout->addWidget(summary_,1);
        status_=new QLabel;
        status_->setWordWrap(true);
        status_->setTextFormat(Qt::PlainText);
        layout->addWidget(status_);
        save_=new QPushButton("Сохранить проверенный план в очередь");
        save_->setObjectName("boosty_plan_save");
        save_->setAutoDefault(false);
        layout->addWidget(save_);
        auto *close=new QPushButton("Отмена");
        close->setAutoDefault(false);
        layout->addWidget(close);
        connect(close,&QPushButton::clicked,this,&QDialog::reject);
        connect(check_,&QPushButton::clicked,this,[this]{review();});
        connect(save_,&QPushButton::clicked,this,[this]{save();});
        connect(creator_,&QComboBox::currentIndexChanged,this,[this]{levels();});
        connect(access_,&QComboBox::currentIndexChanged,this,[this]{levels();});
        connect(level_,&QComboBox::currentIndexChanged,this,[this]{invalidate();});
        connect(date_,&QDateTimeEdit::dateTimeChanged,this,[this]{invalidate();});
        for (auto *box:{first_,last_,part_,chars_,count_,days_})
            connect(box,&QSpinBox::valueChanged,this,[this]{invalidate();});
        levels();
    }
private:
    void levels() {
        level_->clear();
        const bool publicAccess=access_->currentData().toString()=="public";
        if (publicAccess) level_->addItem("Не требуется",0);
        else for (const auto &entry:options_["levels"].toArray()) {
            const auto row=entry.toObject();
            if (row["account_id"].toInteger()==creator_->currentData().toLongLong())
                level_->addItem(row["name"].toString()+" · "+row["price_text"].toString(),
                                row["id"].toInteger());
        }
        level_->setEnabled(!publicAccess);
        invalidate();
    }
    QJsonObject selection() const {
        const auto level=level_->currentData().toLongLong();
        return {{"creator",creator_->currentData().toLongLong()},{"source",source_},
            {"first",first_->value()},{"last",last_->value()},{"first_part",part_->value()},
            {"first_publish_at",date_->dateTime().toString("yyyy-MM-dd'T'HH:mm")},
            {"interval_days",days_->value()},{"access_mode",access_->currentData().toString()},
            {"level",level>0?QJsonValue(level):QJsonValue(QJsonValue::Null)},
            {"char_limit",chars_->value()},{"chapters_per_part",count_->value()}};
    }
    QJsonObject body() const {
        return {{"selection",selection()},{"now",QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss")}};
    }
    void invalidate() {
        reviewed_={};
        summary_->clear();
        save_->setEnabled(false);
        check_->setEnabled(creator_->currentData().toLongLong()>0 && last_->value()>=first_->value()
            && last_->value()-first_->value()<256 && level_->count()>0);
        status_->setText("План не проверен.");
    }
    void review() {
        invalidate();
        if (!check_->isEnabled()) return;
        const auto submitted=body();
        auto value=request(program_,scope_,"--boosty-plan-review",submitted,this);
        const auto items=value["items"].toArray();
        const QRegularExpression hash("^[0-9a-f]{64}$");
        if (value["status"]!="BOOSTY_PLAN_REVIEW" || value["selection"].toObject()!=submitted["selection"].toObject()
            || value["owner"].toInteger()!=scope_.value(1).toLongLong()
            || value["project"].toInteger()!=scope_.value(2).toLongLong()
            || value["remote_requests"]!=QJsonValue(0)
            || value["production_authority"]!=QJsonValue(false)
            || !hash.match(value["fingerprint"].toString()).hasMatch() || items.isEmpty()) {
            status_->setText("План отклонён. Проверьте диапазон готовых глав, уже занятые части, "
                             "уровень подписки, лимит символов и будущую дату.");
            return;
        }
        reviewed_=value;
        QString text;
        for (const auto &entry:items) {
            const auto row=entry.toObject();
            text+=QString("Часть %1 · главы %2–%3 · %4 симв. · %5\n")
                .arg(row["part"].toInteger()).arg(row["first"].toInteger())
                .arg(row["last"].toInteger()).arg(row["chars"].toInteger())
                .arg(row["scheduled_at"].toString());
        }
        summary_->setPlainText(text+"\nSHA-256: "+value["fingerprint"].toString());
        save_->setEnabled(true);
        status_->setText(QString("Готово частей: %1. Сохранение не является публикацией.").arg(items.size()));
    }
    void save() {
        if (reviewed_.isEmpty() || reviewed_["selection"].toObject()!=selection()) return;
        auto submitted=body();
        submitted["expected"]=reviewed_["fingerprint"];
        submitted["consent"]="SAVE_LOCAL_BOOSTY_QUEUE_ONLY";
        const auto total=reviewed_["items"].toArray().size();
        save_->setEnabled(false);
        const auto result=request(program_,scope_,"--boosty-plan-save",submitted,this);
        if (result["status"]=="BOOSTY_PLAN_SAVED"
            && result["fingerprint"]==submitted["expected"] && result["saved"].toInteger(-1)==total
            && result["remote_requests"]==QJsonValue(0) && result["production_authority"]==QJsonValue(false)) {
            accept();
            return;
        }
        invalidate();
        status_->setText("Сохранение не подтверждено. Проверьте очередь и сформируйте новый план. "
                         "Повтор не перезаписывает существующие части.");
    }
    QString program_;
    QStringList scope_;
    qint64 source_;
    QJsonObject options_,reviewed_;
    QComboBox *creator_=nullptr,*access_=nullptr,*level_=nullptr;
    QSpinBox *first_=nullptr,*last_=nullptr,*part_=nullptr,*chars_=nullptr,*count_=nullptr,*days_=nullptr;
    QDateTimeEdit *date_=nullptr;
    QPlainTextEdit *summary_=nullptr;
    QLabel *status_=nullptr;
    QPushButton *check_=nullptr,*save_=nullptr;
};
}

bool runBoostyPlanDialog(const QString &program,const QStringList &scope,
                        qint64 source,const QJsonArray &indexes,QWidget *parent) {
    if (source<=0 || scope.size()!=3) return false;
    const auto options=request(program,scope,"--boosty-plan-options",{},parent);
    if (!options["accounts"].isArray() || options["remote_requests"]!=QJsonValue(0)) {
        QMessageBox::warning(parent,"Boosty","Не удалось прочитать локальные настройки публикации.");
        return false;
    }
    if (options["accounts"].toArray().isEmpty()) {
        QMessageBox::information(parent,"Boosty","В импортированной копии нет аккаунтов Boosty. "
                                 "Добавление и авторизация новых аккаунтов ещё не подключены.");
        return false;
    }
    PlanDialog dialog(program,scope,source,indexes,options,parent);
    return dialog.exec()==QDialog::Accepted;
}
