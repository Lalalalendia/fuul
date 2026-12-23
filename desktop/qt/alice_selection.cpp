// Explicit single-request adapter. The ordinary FUUL package does not start
// or install the separate Alice service; only the selected text is sent.
#include "translation_dialog.h"
#include "window.h"
#include "workspace_legacy_profile.h"
#include <QDialogButtonBox>
#include <QFileInfo>
#include <QDir>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressBar>
#include <QVBoxLayout>

namespace {
constexpr qint64 maxOutput=12*1024*1024;

class AliceWait final : public QDialog {
public:
    AliceWait(const QString &program,const QStringList &args,const QByteArray &request,QWidget *parent)
        :QDialog(parent),request_(request) {
        setObjectName("alice_selection_wait");
        setWindowTitle("Alice — редактура выделения");
        setModal(true);
        resize(480,160);
        auto *root=new QVBoxLayout(this);
        status_=new QLabel("Проверка сохранённой главы и локального адаптера; ожидается ответ…");
        status_->setWordWrap(true);
        status_->setTextFormat(Qt::PlainText);
        root->addWidget(status_);
        auto *progress=new QProgressBar;
        progress->setRange(0,0);
        root->addWidget(progress);
        auto *stop=new QPushButton("Остановить ожидание");
        stop->setObjectName("alice_selection_stop");
        root->addWidget(stop);
        connect(stop,&QPushButton::clicked,this,&AliceWait::reject);
        timeout_.setSingleShot(true);
        connect(&timeout_,&QTimer::timeout,this,[this]{abort("Истекло время ожидания");});
        connect(&process_,&QProcess::started,this,[this]{
            if (process_.write(request_)!=request_.size()) {abort("Не удалось передать запрос");return;}
            process_.closeWriteChannel();
        });
        connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
        connect(&process_,&QProcess::readyReadStandardOutput,this,[this]{
            const auto part=process_.readAllStandardOutput();
            if (part.size()>maxOutput-output_.size()) {abort("Превышен размер ответа");return;}
            output_+=part;
        });
        connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
            if (error==QProcess::FailedToStart) abort("Не удалось запустить исполнитель FUUL");
        });
        connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,[this](int code,QProcess::ExitStatus exit){
                timeout_.stop();
                if (aborted_) {QDialog::reject();return;}
                const auto part=process_.readAllStandardOutput();
                if (part.size()>maxOutput-output_.size() || code!=0 || exit!=QProcess::NormalExit) {
                    message_="Ответ не подтверждён: проверьте локальный Alice, выделение и глоссарий";
                    QDialog::reject();
                    return;
                }
                output_+=part;
                QJsonParseError error;
                const auto document=QJsonDocument::fromJson(output_,&error);
                if (error.error!=QJsonParseError::NoError || !document.isObject()) {
                    message_="Некорректный отчёт исполнителя";
                    QDialog::reject();
                    return;
                }
                receipt_=document.object();
                QDialog::accept();
            });
        process_.setProgram(program);
        process_.setArguments(args);
    }

    ~AliceWait() override {
        disconnect(&process_,nullptr,this,nullptr);
        if (process_.state()!=QProcess::NotRunning) {
            process_.kill();
            process_.waitForFinished(3000);
        }
    }

    void start() {timeout_.start(380000);process_.start();}
    void reject() override {abort("Ожидание остановлено; внешний запрос мог продолжиться");}
    bool stopped() const {return process_.state()==QProcess::NotRunning;}
    QJsonObject receipt() const {return receipt_;}
    QString message() const {return message_;}
    bool cancelled() const {return aborted_;}

private:
    void abort(const QString &reason) {
        if (aborted_) return;
        aborted_=true;
        message_=reason;
        timeout_.stop();
        if (process_.state()==QProcess::NotRunning) QDialog::reject();
        else {status_->setText(reason);process_.kill();}
    }

    const QByteArray request_;
    QByteArray output_;
    QProcess process_;
    QTimer timeout_;
    QLabel *status_=nullptr;
    bool aborted_=false;
    QJsonObject receipt_;
    QString message_;
};

bool previewProposal(QWidget *parent,const QJsonObject &result) {
    QDialog dialog(parent);
    dialog.setObjectName("alice_selection_proposal");
    dialog.setWindowTitle("Alice — проверить предлагаемую правку");
    dialog.resize(780,550);
    auto *root=new QVBoxLayout(&dialog);
    auto *note=new QLabel("Сверьте смысл и имена. Локальные ограничения не гарантируют смысловую точность. Принятие создаёт несохранённый черновик.");
    note->setWordWrap(true);
    root->addWidget(note);
    for (const auto &field:QStringList{"before","after","reason"}) {
        auto *label=new QLabel(field=="before"?"Было":field=="after"?"Предлагается":"Причина");
        root->addWidget(label);
        auto *text=new QPlainTextEdit(result[field].toString());
        text->setReadOnly(true);
        root->addWidget(text,field=="reason"?1:2);
    }
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Принять в редактор");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    root->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted;
}
}

bool Window::aliceSelectionAvailable() const {
    return workspaceRegistry_ && managedProfile_ && !fixtureMode_ && fixtureWritable()
        && loaded() && batchMode() && !backend_.arguments().isEmpty()
        && isLiveWorkspace(QFileInfo(backend_.arguments().front()).dir().absolutePath());
}

QJsonObject Window::reviewAliceSelection(qint64 account,qint64 project,qint64 source,qint64 chapter,
        const QString &revision,const QString &selection,QWidget *parent) {
    if (!aliceSelectionAvailable() || account<=0 || project<=0 || source<=0 || chapter<=0 ||
        revision.size()!=64 || selection.isEmpty()) return {};
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return {};
    const auto root=QFileInfo(backend_.arguments().front()).dir().absolutePath();
    const auto observer=translationTaskObserver(account,project,source);
    const auto report=[&](TaskState state,const QString &status) {
        TaskSnapshot snapshot;
        snapshot.kind="Литредактирование";
        snapshot.executor="Alice · локальный адаптер";
        snapshot.status=status;
        snapshot.network="127.0.0.1:8765; текущая связь с провайдером отдельно не измеряется";
        snapshot.state=state;
        snapshot.rows.append(TaskRow{QString("Глава #%1 · выделение").arg(chapter),state});
        observer(snapshot);
    };
    const QJsonObject payload{{"chapter",chapter},{"revision",revision},{"selection",selection},
        {"consent","SEND_SELECTED_TEXT_TO_LOCAL_ALICE_ONCE"}};
    AliceWait job(batchExecutor_,{"--alice-selection",root,QString::number(account),
        QString::number(project),QString::number(source)},QJsonDocument(payload).toJson(QJsonDocument::Compact),parent);
    collectionActive_=true;
    collectionJob_=&job;
    report(TaskState::Running,"Ожидание проверенной правки Alice");
    // Start from the modal event loop, including immediate process failure.
    QTimer::singleShot(0,&job,[&]{job.start();});
    const auto outcome=job.exec();
    collectionJob_.clear();
    collectionActive_=false;
    if (!job.stopped()) collectionUncertain_=true;
    const auto result=job.receipt();
    const QJsonArray expected{account,project,source};
    const bool identity=result["scope"]==QJsonValue(expected) && result["chapter"].toInteger()==chapter
        && result["revision"]==revision && result["before"]==selection && result["cache_written"]==QJsonValue(false);
    const bool noChange=result["status"]=="NO_CHANGE";
    const bool proposal=result["status"]=="PROPOSAL" && result["after"].isString()
        && !result["after"].toString().trimmed().isEmpty() && result["html"].isString()
        && !result["html"].toString().isEmpty() && result["reason"].isString();
    if (outcome!=QDialog::Accepted || !identity || (!noChange && !proposal)) {
        const auto message=job.message().isEmpty()?QString("Ответ Alice не подтверждён"):job.message();
        report(job.cancelled()?TaskState::Stopped:TaskState::Held,message);
        QMessageBox::information(parent,"Alice",message+". Автоматического повтора нет; текст не изменён.");
        return {};
    }
    report(TaskState::Success,noChange?"Alice не предложила изменений":"Правка получена; требуется ручное принятие");
    return result;
}

void TranslationDialog::aliceSelection() {
    if (!alice_->isEnabled() || !host_ || dirty_ || tabs_->currentIndex()>1) return;
    auto *view=tabs_->currentIndex()==0?preview_:rich_;
    const auto cursor=view->textCursor();
    const auto selection=cursor.selectedText().trimmed();
    if (!cursor.hasSelection() || selection.size()<2 || selection.size()>12000 ||
        selection.contains(QChar(0x2029)) || selection.contains(QChar(0x2028)) ||
        selection.contains('\n') || selection.contains('\r')) {
        QMessageBox::information(this,"Alice","Выделите уникальный русский фрагмент внутри одного абзаца (до 12 000 символов).");
        return;
    }
    if (QMessageBox::question(this,"Alice — отправка выделения",
        QString("Отправить выделенный фрагмент (%1 символов) и совпавшие канонические термины локальному сервису 127.0.0.1:8765? "
                "Он может передать их Alice. Требуется отдельно запущенный адаптер. Один запрос, без автоматического повтора.")
            .arg(selection.size()),QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    const auto original=html_,revision=revision_;
    const auto chapter=chapter_;
    const auto result=host_->reviewAliceSelection(account_,project_,source_,chapter,revision,selection,this);
    updateControls();
    if (result["status"]=="NO_CHANGE") {
        QMessageBox::information(this,"Alice","Изменений не предложено. Это не подтверждает качество всей главы.");
        return;
    }
    if (result["status"]!="PROPOSAL" || !previewProposal(this,result)) return;
    if (!ready_ || dirty_ || saving_ || html_!=original || revision_!=revision || chapter_!=chapter ||
        !host_->fixtureWritable()) return;
    setCanonical(result["html"].toString());
    dirty_=true;
    showQc();
    updateControls();
}
