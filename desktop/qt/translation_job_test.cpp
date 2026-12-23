#include "window.h"
#include "project_card.h"
#include <QListView>
#include "collection_dialog.h"
#include "live_translation_settings.h"
#include <QApplication>
#include <QJsonArray>
#include <QComboBox>
#include <QDialogButtonBox>
#include <QPlainTextEdit>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QTest>
#include <functional>

namespace {
bool await(const std::function<bool()> &predicate,int budget=20000) {
    QElapsedTimer clock;
    clock.start();
    while (!predicate() && clock.elapsed()<budget) QTest::qWait(25);
    return predicate();
}

bool settingsExercise() {
    const QString first(64,QChar('a')),second(64,QChar('b'));
    const QJsonObject eligible{{"remaining",17},{"eligible",true}};
    const QJsonObject blocked{{"remaining",0},{"eligible",false}};
    const QJsonObject firstKey{{"key_sha256",first},{"auth","verified"},
        {"models",QJsonObject{{"gemini-2.5-flash",eligible},{"gemini-2.5-flash-lite",blocked}}}};
    const QJsonObject secondKey{{"key_sha256",second},{"auth","verified"},
        {"models",QJsonObject{{"gemini-2.5-flash",eligible},{"gemini-2.5-flash-lite",eligible}}}};
    const QJsonObject original{{"model_id","gemini-2.5-flash"},
        {"custom_prompt","Original prompt"},
        {"request",QJsonObject{{"stream",false},{"temperature",0.2},{"thinking_enabled",true}}},
        {"account",99},{"key_sha256",first},{"key_review",QJsonArray{firstKey,secondKey}}};
    QJsonObject draft;
    bool interacted=false;
    QTimer::singleShot(0,[&]{
        auto *dialog=QApplication::activeModalWidget();
        auto *models=dialog?dialog->findChild<QComboBox*>("live_settings_model"):nullptr;
        auto *prompt=dialog?dialog->findChild<QPlainTextEdit*>("live_settings_prompt"):nullptr;
        auto *keys=dialog?dialog->findChild<QComboBox*>("live_settings_key"):nullptr;
        auto *buttons=dialog?dialog->findChild<QDialogButtonBox*>("live_settings_buttons"):nullptr;
        const auto id=QStringLiteral("gemini-2.5-flash-lite");
        if (!models || !prompt || !keys || !buttons || models->findData(id)<0) {
            if (auto *modal=qobject_cast<QDialog*>(dialog)) modal->reject();
            return;
        }
        models->setCurrentIndex(models->findData(id));
        if (buttons->button(QDialogButtonBox::Ok)->isEnabled() || keys->findData(second)<0) {
            qobject_cast<QDialog*>(dialog)->reject();
            return;
        }
        keys->setCurrentIndex(keys->findData(second));
        prompt->setPlainText("Edited prompt");
        interacted=true;
        buttons->button(QDialogButtonBox::Ok)->click();
    });
    if (!editLiveTranslationSettings(original,draft,nullptr) || !interacted) return false;
    if (draft["model_id"]!="gemini-2.5-flash-lite" || draft["custom_prompt"]!="Edited prompt"
        || draft.contains("account") || draft.contains("key_review") || draft["key_sha256"]!=second
        || draft["request"].toObject()["thinking_enabled"]!=QJsonValue(true)
        || original["custom_prompt"]!="Original prompt") return false;
    const auto previous=draft;
    QTimer::singleShot(0,[]{
        if (auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget())) dialog->reject();
    });
    return !editLiveTranslationSettings(original,draft,nullptr) && draft==previous;
}

bool exercise(Window &window,ProjectCard *card,const QString &output,bool cancel) {
    auto *button=card->findChild<QPushButton*>("card_translate_source");
    CollectionDialog *job=nullptr;
    auto failure=[&](const char *stage) {
        QFile file(QDir(output).filePath("translation-failure.txt"));
        if (file.open(QIODevice::WriteOnly)) {
            file.write(stage);
            file.write("\n");
            if (job) file.write(job->fixtureDiagnostic());
        }
        if (job) job->grab().save(QDir(output).filePath("translation-failure.png"));
        else card->grab().save(QDir(output).filePath("translation-failure.png"));
        return false;
    };
    if (!button || !button->isEnabled()) return failure("translation-button-disabled");
    QTest::mouseClick(button,Qt::LeftButton);
    job=static_cast<CollectionDialog*>(window.findChild<QDialog*>("translation_job"));
    if (!job || !job->isVisible() || window.collectionIdle()) return failure("admission");
    auto *stop=job->findChild<QPushButton*>("collection_stop");
    auto *close=job->findChild<QPushButton*>("collection_close");
    auto *status=job->findChild<QLabel*>("collection_status");
    if (!stop || !close || !status || close->isEnabled()) return failure("controls");
    if (cancel) {
        QTest::mouseClick(stop,Qt::LeftButton);
        if (stop->isEnabled() || window.collectionIdle()) return failure("stop");
    }
    if (!await([&]{return close->isEnabled();},90000)) return failure("timeout");
    const auto expected=cancel?"Отменено: очередь сохранена, перевод не записан":"Готово: перевод сохранён в SQLite";
    if (status->text()!=expected || !job->confirmed() || job->cancelled()!=cancel ||
        !job->grab().save(QDir(output).filePath(cancel?"cancelled.png":"saved.png"))) return failure("receipt");
    QTest::mouseClick(close,Qt::LeftButton);
    if (!await([&]{return window.collectionIdle() && !window.findChild<QDialog*>("translation_job")
        && card->loaded() && card->sourceLoaded();})) {
        job=nullptr;
        return failure("card-refresh");
    }
    const auto *tasks=card->findChild<QListView*>("card_tasks_list");
    const auto *taskProgress=card->findChild<QProgressBar*>("card_tasks_progress");
    const auto *taskStatus=card->findChild<QLabel*>("card_tasks_status");
    if (!tasks || !taskProgress || !taskStatus || tasks->model()->rowCount()!=1
        || taskProgress->value()!=(cancel?0:1) || taskProgress->maximum()!=1
        || !taskStatus->text().contains(cancel?"Отменено":"Готово")) {
        job=nullptr;
        return failure("task-monitor");
    }
    return true;
}
}

int runTranslationTest(Window &window,const QString &output) {
    if (!QDir().mkpath(output)) return 140;
    if (!settingsExercise()) return 151;
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!tabs || !projects) return 141;
    tabs->setCurrentIndex(1);
    if (!await([&]{return window.loaded() && projects->model()->rowCount()==1;})) return 142;
    const auto index=projects->model()->index(0,1);
    projects->scrollTo(index);
    const auto point=projects->visualRect(index).center();
    QTest::mouseClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    QTest::mouseDClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    ProjectCard *card=nullptr;
    if (!await([&]{
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->loaded() && card->sourceLoaded();
    })) return 143;
    auto *workspace=card->findChild<QTabWidget*>("workspace_tabs");
    auto *toc=card->findChild<QTableWidget*>("card_source_toc");
    auto *button=card->findChild<QPushButton*>("card_translate_source");
    if (!workspace || !toc || !button || toc->rowCount()!=3) return 144;
    workspace->setCurrentIndex(1);
    toc->clearSelection();
    toc->selectRow(2);
    if (button->isEnabled()) return 145;
    toc->clearSelection();
    toc->selectRow(0);
    if (!exercise(window,card,output,true) || toc->item(0,5)->text().toLongLong()>0) return 146;
    toc->clearSelection();
    toc->selectRow(0);
    if (!exercise(window,card,output,false) || !await([&]{return toc->item(0,5)->text().toLongLong()>0;}))
        return 147;
    toc->clearSelection();
    toc->selectRow(0);
    if (button->isEnabled()) return 148;
    card->reject();
    if (!await([&]{return !window.findChild<QDialog*>("project_card");})) return 149;
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 150;
    result.write("PASS real Qt controlled translation, cancellation, persisted result and protected target\n");
    return 0;
}
