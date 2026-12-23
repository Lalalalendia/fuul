#include "project_card.h"
#include <QListView>
#include <QProgressBar>
#include <QAbstractButton>
#include <QApplication>
#include <QComboBox>
#include <QElapsedTimer>
#include <QListWidget>
#include <QMessageBox>
#include <QPushButton>
#include <QSpinBox>
#include <QTest>
#include <QTimer>

int exerciseGlossaryGeneration(ProjectCard &card) {
    auto *tabs=card.findChild<QTabWidget*>("card_tabs");
    auto *button=card.findChild<QPushButton*>("glossary_generate");
    auto *table=card.findChild<QTableWidget*>("card_glossary_table");
    auto *save=card.findChild<QPushButton*>("glossary_save");
    if (!tabs || !button || !table || !save) return 171;
    tabs->setCurrentIndex(4);
    QElapsedTimer clock;
    clock.start();
    while (!button->isEnabled() && clock.elapsed()<20000) QTest::qWait(25);
    if (!button->isEnabled() || table->rowCount()!=3 || save->isEnabled()) return 172;
    bool prepared=false,approved=false,stopped=false,closed=false;
    QTimer monitor;
    monitor.setInterval(50);
    QObject::connect(&monitor,&QTimer::timeout,&card,[&]{
        auto *modal=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!modal) return;
        if (modal->objectName()=="glossary_generation_review" && !prepared) {
            auto *chapters=modal->findChild<QListWidget*>("glossary_generation_chapters");
            auto *model=modal->findChild<QComboBox*>("glossary_generation_model");
            auto *key=modal->findChild<QComboBox*>("glossary_generation_key");
            auto *draft=modal->findChild<QPushButton*>("glossary_generation_draft");
            auto *approve=modal->findChild<QPushButton*>("glossary_generation_approve");
            auto *latest=modal->findChild<QPushButton*>("glossary_generation_latest");
            auto *clear=modal->findChild<QPushButton*>("glossary_generation_clear");
            auto *count=modal->findChild<QLabel*>("glossary_generation_selection_count");
            if (!chapters||chapters->count()!=2||!model||!key||!draft||!approve||!latest||!clear||!count) { modal->reject(); return; }
            clear->click();
            if (draft->isEnabled() || !count->text().contains("0 / 10")) { modal->reject(); return; }
            latest->click();
            if (!count->text().contains("2 / 10") || chapters->item(0)->checkState()!=Qt::Checked ||
                chapters->item(1)->checkState()!=Qt::Checked) { modal->reject(); return; }
            const int index=model->findText("gemini-2.5-flash");
            if (index<0) { modal->reject(); return; }
            model->setCurrentIndex(index);
            if (key->count()!=1 || !draft->isEnabled()) { modal->reject(); return; }
            draft->click();
            if (!approve->isEnabled()) { modal->reject(); return; }
            prepared=true;
            QTimer::singleShot(0,modal,[approve]{approve->click();});
        } else if (modal->objectName()=="glossary_generation_consent") {
            auto *box=qobject_cast<QMessageBox*>(modal);
            if (!box || box->defaultButton()!=box->button(QMessageBox::No)) { modal->reject(); return; }
            approved=true;
            box->button(QMessageBox::Yes)->click();
        } else if (modal->objectName()=="glossary_generation_job") {
            auto *send=modal->findChild<QPushButton*>("glossary_send");
            auto *stop=modal->findChild<QPushButton*>("glossary_stop");
            auto *close=modal->findChild<QPushButton*>("glossary_close");
            if (!send||!stop||!close) { modal->reject(); return; }
            if (send->isEnabled() && !stopped) {
                stopped=true;
                stop->click(); // Never click send: zero external requests.
            }
            if (close->isEnabled()) {
                auto *status=modal->findChild<QLabel*>("glossary_job_status");
                closed=status && status->text().startsWith("Пауза.");
                close->click();
            }
        }
    });
    monitor.start();
    button->click();
    monitor.stop();
    const auto *tasks=card.findChild<QListView*>("card_tasks_list");
    const auto *taskProgress=card.findChild<QProgressBar*>("card_tasks_progress");
    const auto *taskStatus=card.findChild<QLabel*>("card_tasks_status");
    const bool taskPaused=tasks && taskProgress && taskStatus && tasks->model()->rowCount()==1
        && tasks->model()->index(0,0).data().toString().contains("Остановлено")
        && taskProgress->value()==0 && taskProgress->format().contains("Запросов")
        && taskStatus->text().contains("Пауза.");
    return prepared && approved && stopped && closed && taskPaused && table->rowCount()==3 && !save->isEnabled()?0:173;
}
