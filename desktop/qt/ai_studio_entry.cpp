//! Native AI Studio Web entry. Retained candidates are not accepted database translations.
#include "window.h"
#include "workspace_legacy_profile.h"
#include "rulate_driver_choice.h"
#include <QComboBox>
#include <QCheckBox>
#include <QDesktopServices>
#include <QDialogButtonBox>
#include <QDir>
#include <QElapsedTimer>
#include <QFileInfo>
#include <QFormLayout>
#include <QJsonDocument>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QProgressDialog>
#include <QSet>
#include <QSpinBox>
#include <QUrl>
#include <QCoreApplication>

namespace {
QJsonObject options(const QString &root,int count,QWidget *parent) {
    QDialog dialog(parent);
    dialog.setWindowTitle("AI Studio Web");
    auto *form=new QFormLayout(&dialog);
    auto *notice=new QLabel(QString("Отправить %1 выбранных глав в Google AI Studio. "
        "Используется видимый Chrome. Готовые ответы сохраняются в локальные черновики и, при выборе, в БД без отметки о проверке качества.").arg(count));
    notice->setWordWrap(true);
    form->addRow(notice);
    auto *profile=new QComboBox;
    profile->setEditable(true);
    profile->addItem("Default");
    const QDir profiles(QDir(root).filePath("ai_studio/profiles"));
    for (const auto &name:profiles.entryList(QDir::Dirs|QDir::NoDotAndDotDot|QDir::NoSymLinks))
        if (name!="Default") profile->addItem(name);
    form->addRow("Профиль Chrome",profile);
    auto *model=new QComboBox;
    model->setEditable(true);
    model->addItems({"Gemini 2.5 Pro","Gemini 3 Pro Preview","Gemini 3 Flash Preview"});
    form->addRow("Название модели в AI Studio",model);
    auto *prompt=new QPlainTextEdit("Переведи весь присланный текст на русский язык литературно и точно. "
        "Сохрани абзацы, смысл и имена. Не сокращай, не добавляй комментарии. Верни только перевод.");
    form->addRow("System Instructions",prompt);
    auto *timeout=new QSpinBox;
    timeout->setRange(60,1800);
    timeout->setValue(600);
    timeout->setSuffix(" с");
    form->addRow("Таймаут главы",timeout);
    auto *save=new QCheckBox("Сохранять завершённые переводы в БД");
    save->setChecked(true);
    form->addRow(save);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Отправить");
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    form->addRow(buttons);
    dialog.resize(620,380);
    if (dialog.exec()!=QDialog::Accepted) return {};
    return {{"profile",profile->currentText().trimmed()},{"model",model->currentText().trimmed()},
        {"system_instruction",prompt->toPlainText()},{"timeout",timeout->value()},
        {"save_to_db",save->isChecked()}};
}

QJsonObject execute(const QString &program,const QStringList &args,const QByteArray &input,
                    int count,int timeout,QWidget *parent,const TaskObserver &observer) {
    auto publish=[&](TaskState state,const QString &status,int drafts) {
        if (!observer) return;
        TaskSnapshot snapshot;
        snapshot.kind="Перевод";
        snapshot.executor="AI Studio Web · Chrome";
        snapshot.status=status;
        snapshot.network="Браузерный режим; состояние сети отдельно не измеряется";
        snapshot.state=state;
        snapshot.total=count;
        snapshot.done=drafts;
        snapshot.progressFormat="Черновиков %v / %m";
        snapshot.rows.append(TaskRow{QString("Пакет AI Studio · %1 глав").arg(count),state});
        observer(snapshot);
    };
    publish(TaskState::Waiting,"Открытие Chrome…",-1);
    QProgressDialog wait("AI Studio Web: открытие Chrome…","Остановить",0,count,parent);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.setAutoClose(false);
    wait.setAutoReset(false);
    wait.show();
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000) || process.write(input)!=input.size()) {
        process.kill();
        process.waitForFinished(3000);
        return {};
    }
    QElapsedTimer clock,stopClock;
    clock.start();
    bool stopped=false,ok=true;
    int lastDrafts=-1;
    QByteArray output,progress;
    const auto budget=120000LL+1000LL*(timeout+700)*count;
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        output+=process.readAllStandardOutput();
        progress+=process.readAllStandardError();
        while (progress.contains('\n')) {
            const auto end=progress.indexOf('\n');
            const auto line=progress.left(end).trimmed();
            progress.remove(0,end+1);
            const QByteArray prefix("AI_STUDIO_PROGRESS ");
            if (!line.startsWith(prefix)) continue;
            const auto parts=line.mid(prefix.size()).split('/');
            if (parts.size()==2) {
                bool parsed=false;
                const auto done=parts[0].toInt(&parsed);
                bool parsedTotal=false;
                const auto total=parts[1].toInt(&parsedTotal);
                if (parsed && parsedTotal && total==count && done>=0 && done<=count && done>=lastDrafts) {
                    wait.setValue(done);
                    const auto status=QString("AI Studio: сохранены черновики %1/%2").arg(done).arg(count);
                    wait.setLabelText(status);
                    if (done!=lastDrafts) publish(TaskState::Running,status,done);
                    lastDrafts=done;
                }
            }
        }
        if (progress.size()>16384) progress.clear();
        if (wait.wasCanceled() && !stopped) {
            stopped=true;
            publish(TaskState::Running,"Остановка после текущей операции",lastDrafts);
            stopClock.start();
            process.write("x",1);
            process.closeWriteChannel();
        }
        if (output.size()>4*1024*1024 || clock.elapsed()>budget
            || (stopped && stopClock.elapsed()>90000)) {
            ok=false;
            process.kill();
            process.waitForFinished(3000);
            break;
        }
        QCoreApplication::processEvents();
    }
    output+=process.readAllStandardOutput();
    if (!ok || process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0
        || output.size()>4*1024*1024) return {};
    return QJsonDocument::fromJson(output).object();
}
}

bool Window::aiStudioAvailable() const {
    return workspaceRegistry_ && managedProfile_ && !fixtureMode_ && loaded() && collectionIdle()
        && !backend_.arguments().isEmpty()
        && isLiveWorkspace(QFileInfo(backend_.arguments().front()).absolutePath());
}

bool Window::aiStudioSelection(const QJsonArray &chapters,qint64 source) const {
    if (source<=0 || chapters.isEmpty() || chapters.size()>32) return false;
    QSet<qint64> seen;
    for (const auto &value:chapters) {
        const auto row=value.toObject();
        const auto id=row["chapter_index"].toInteger();
        if (id<=0 || seen.contains(id) || row["project_source_id"].toInteger()!=source
            || row["parse_status"]!="saved" || row["working_text_len"].toInteger()<=0
            || row["translation_status"]=="translating"
            || row["translated_text_len"].toInteger()!=0 || !row["publish_status"].toString().isEmpty())
            return false;
        seen.insert(id);
    }
    return true;
}

void Window::runAiStudio(qint64 account,qint64 project,qint64 source,const QJsonArray &chapters,QWidget *parent) {
    if (!aiStudioAvailable() || account<=0 || project<=0 || !aiStudioSelection(chapters,source)) return;
    const auto root=QFileInfo(backend_.arguments().front()).absolutePath();
    auto request=options(root,chapters.size(),parent);
    if (request.isEmpty() || !aiStudioAvailable()) return;
    collectionActive_=true;
    updateCounters();
    const auto driver=chooseRulateDriver(root,parent);
    if (driver.isEmpty()) {
        collectionActive_=false;
        updateCounters();
        return;
    }
    QJsonArray indexes;
    for (const auto &row:chapters) indexes.append(row.toObject()["chapter_index"]);
    request["account"]=account;
    request["project"]=project;
    request["source"]=source;
    request["chapters"]=indexes;
    request["consent"]="SEND_SELECTED_CHAPTERS_TO_AI_STUDIO";
    const auto input=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    const auto observer=translationTaskObserver(account,project,source);
    const auto result=execute(backend_.program(),{"--ai-studio-web",root,driver},input,
        chapters.size(),request["timeout"].toInt(),parent,observer);
    collectionActive_=false;
    updateCounters();
    const auto saved=result["saved"].toInteger(-1);
    const auto completed=result["completed"].toInteger(-1);
    const bool confirmed=result["mode"]=="AI_STUDIO_WEB" && saved>=0 && saved<=chapters.size()
        && completed>=0 && completed<=chapters.size();
    TaskSnapshot snapshot;
    snapshot.kind="Перевод";
    snapshot.executor="AI Studio Web · Chrome";
    snapshot.network="Браузерный режим; текущее состояние сети не измерялось";
    snapshot.total=static_cast<int>(chapters.size());
    snapshot.done=confirmed?static_cast<int>(saved):-1;
    snapshot.state=!confirmed?TaskState::Held:
        result["status"]=="DATABASE_SAVED" && saved==chapters.size()?TaskState::Success:
        result["status"]=="CANDIDATES_READY"?TaskState::Waiting:TaskState::Held;
    snapshot.status=!confirmed?"HOLD: отчёт AI Studio не подтверждён":
        QString("Ответов: %1/%2 · сохранено в БД: %3").arg(completed).arg(chapters.size()).arg(saved);
    snapshot.rows.append(TaskRow{QString("Пакет AI Studio · %1 глав").arg(chapters.size()),snapshot.state});
    observer(snapshot);
    const auto message=confirmed?QString("Ответов: %1/%2. Сохранено в БД: %3. %4\n%5")
        .arg(result["completed"].toInteger()).arg(chapters.size()).arg(result["saved"].toInteger())
        .arg(result["status"]=="DATABASE_SAVED"?"Переводы сохранены, качество не проверено.":
            (result["status"]=="CANDIDATES_READY"?"Готово к проверке.":"Требуется проверка."))
        .arg(result["error"].toString().left(300)):
        QString("Отчёт не получен. Не повторяйте отправку до проверки сохранённых намерений.");
    QMessageBox box(QMessageBox::Information,"AI Studio Web",
        message+"\nЧерновики сохранены отдельно; существующие переводы не перезаписываются.",QMessageBox::Ok,parent);
    box.setTextFormat(Qt::PlainText);
    auto *open=box.addButton("Папка черновиков",QMessageBox::ActionRole);
    box.exec();
    if (box.clickedButton()==open)
        QDesktopServices::openUrl(QUrl::fromLocalFile(QDir(root).filePath(".fuul-ai-studio-candidates")));
}
