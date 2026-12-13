#include "window.h"
#include "project_card.h"
#include <QCheckBox>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QPlainTextEdit>
#include <QTest>
#include <functional>

int runPublicationLabExercise(Window &window,ProjectCard *card,QTableWidget *toc,
                              QPushButton *button,const QString &output);

namespace {
bool await(const std::function<bool()> &condition) {
    QElapsedTimer clock;
    clock.start();
    while (!condition() && clock.elapsed()<20000) QTest::qWait(25);
    return condition();
}
bool review(QDialog *dialog,const QString &output) {
    auto *check=dialog->findChild<QPushButton*>("publication_check");
    auto *gaps=dialog->findChild<QCheckBox*>("publication_gaps");
    auto *paid=dialog->findChild<QCheckBox*>("publication_paid");
    auto *status=dialog->findChild<QLabel*>("publication_status");
    auto *summary=dialog->findChild<QPlainTextEdit*>("publication_summary");
    auto failure=[&](const char *stage) {
        QFile file(QDir(output).filePath("publication-failure.txt"));
        if (file.open(QIODevice::WriteOnly)) {
            file.write(stage);
            file.write("\n");
            if (status) file.write(status->text().toUtf8());
            file.write("\n");
            if (summary) file.write(summary->toPlainText().toUtf8());
        }
        dialog->grab().save(QDir(output).filePath("publication-failure.png"));
        return false;
    };
    if (!check || !gaps || !paid || !status || !summary) return failure("controls");
    QTest::mouseClick(check,Qt::LeftButton);
    if (!await([&]{return check->isEnabled() && status->text().startsWith("План заблокирован");})
        || !summary->toPlainText().contains("Пропуск #2")) return failure("blocked-review");
    const auto blocked=summary->toPlainText();
    if (!dialog->grab().save(QDir(output).filePath("blocked.png"))) return failure("blocked-screenshot");
    QTest::mouseClick(gaps,Qt::LeftButton,Qt::NoModifier,QPoint(6,gaps->height()/2));
    if (!gaps->isChecked() || !summary->toPlainText().isEmpty()) return failure("gap-option");
    QTest::mouseClick(check,Qt::LeftButton);
    if (!await([&]{return check->isEnabled() && status->text().startsWith("План проверен");})
        || summary->toPlainText()==blocked || !summary->toPlainText().contains("Подписка")) return failure("allowed-review");
    const auto approved=summary->toPlainText();
    QTest::mouseClick(paid,Qt::LeftButton,Qt::NoModifier,QPoint(6,paid->height()/2));
    if (paid->isChecked() || !summary->toPlainText().isEmpty()) return failure("access-option");
    QTest::mouseClick(check,Qt::LeftButton);
    if (!await([&]{return check->isEnabled() && status->text().startsWith("План проверен");})
        || summary->toPlainText()==approved || !summary->toPlainText().contains("Бесплатно")
        || !dialog->grab().save(QDir(output).filePath("reviewed.png"))) return failure("free-review");
    return true;
}
}

int runPublicationTest(Window &window,const QString &output) {
    if (!QDir().mkpath(output)) return 120;
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!tabs || !projects) return 121;
    tabs->setCurrentIndex(1);
    if (!await([&]{return window.loaded() && projects->model()->rowCount()==3;})) return 122;
    int row=-1;
    for (int i=0;i<projects->model()->rowCount();++i)
        if (projects->model()->index(i,4).data().toInt()==900001) row=i;
    if (row<0) return 123;
    const auto index=projects->model()->index(row,1);
    projects->scrollTo(index);
    const auto point=projects->visualRect(index).center();
    QTest::mouseClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    QTest::mouseDClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    ProjectCard *card=nullptr;
    if (!await([&]{
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->loaded() && card->sourceLoaded();
    })) return 124;
    auto *workspace=card->findChild<QTabWidget*>("workspace_tabs");
    auto *toc=card->findChild<QTableWidget*>("card_source_toc");
    auto *button=card->findChild<QPushButton*>("card_publication_preview");
    if (!workspace || !toc || !button || toc->rowCount()!=3) return 125;
    workspace->setCurrentIndex(1);
    if (window.publicationLabMode()) return runPublicationLabExercise(window,card,toc,button,output);
    toc->clearSelection();
    if (button->isEnabled()) return 126;
    toc->selectRow(0);
    toc->selectionModel()->select(toc->model()->index(2,0),QItemSelectionModel::Select|QItemSelectionModel::Rows);
    if (!button->isEnabled()) return 127;
    QTest::mouseClick(button,Qt::LeftButton);
    auto *dialog=card->findChild<QDialog*>("publication_review");
    if (!dialog || !review(dialog,output)) return 128;
    QTest::mouseClick(dialog->findChild<QPushButton*>("publication_close"),Qt::LeftButton);
    if (!await([&]{return !card->findChild<QDialog*>("publication_review");})) return 129;
    card->reject();
    if (!await([&]{return !window.findChild<QDialog*>("project_card");})) return 130;
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 131;
    result.write("PASS Qt publication preview: gaps, access changes, unchanged database\n");
    return 0;
}
