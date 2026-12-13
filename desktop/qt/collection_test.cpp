#include "window.h"
#include "project_card.h"
#include "collection_dialog.h"
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QTest>
#include <functional>

namespace {
bool await(const std::function<bool()> &predicate,int budget=15000) {
    QElapsedTimer clock;
    clock.start();
    while (!predicate() && clock.elapsed()<budget) QTest::qWait(25);
    return predicate();
}

bool exercise(Window &window,ProjectCard *card,const QString &output,bool cancel) {
    auto *button=card->findChild<QPushButton*>("card_collect_source");
    if (!button || !button->isEnabled()) return false;
    QTest::mouseClick(button,Qt::LeftButton);
    auto *job=static_cast<CollectionDialog*>(window.findChild<QDialog*>("collection_job"));
    auto failure=[&](const char *stage) {
        QFile file(QDir(output).filePath("collection-failure.txt"));
        if (file.open(QIODevice::WriteOnly)) {
            file.write(stage);
            file.write("\n");
            if (job) file.write(job->fixtureDiagnostic());
        }
        if (job) job->grab().save(QDir(output).filePath("collection-failure.png"));
        return false;
    };
    if (!job || !job->isVisible() || window.collectionIdle()) return failure("job-admission");
    auto *stop=job->findChild<QPushButton*>("collection_stop");
    auto *close=job->findChild<QPushButton*>("collection_close");
    auto *progress=job->findChild<QProgressBar*>("collection_progress");
    auto *status=job->findChild<QLabel*>("collection_status");
    if (!stop || !close || !progress || !status || close->isEnabled()) return failure("controls");
    if (cancel) {
        if (!await([&]{return (progress->value()>=1 && stop->isEnabled()) || close->isEnabled();},60000)
            || close->isEnabled()) return failure("first-capture");
        QTest::mouseClick(stop,Qt::LeftButton);
        if (stop->isEnabled() || close->isEnabled() || window.collectionIdle()) return failure("stop-click");
    }
    if (!await([&]{return close->isEnabled();},120000)) return failure("terminal-timeout");
    const auto expected=cancel?"Отменено: браузер закрыт, главы не записаны":
        "Готово: добавлено 2, сохранено прежних 1, недоступно 6";
    if (status->text()!=expected || !job->grab().save(QDir(output).filePath(cancel?"cancelled.png":"completed.png")))
        return failure("terminal-result");
    QTest::mouseClick(close,Qt::LeftButton);
    return await([&]{return window.collectionIdle() && !window.findChild<QDialog*>("collection_job")
        && card->loaded() && card->sourceLoaded();});
}
}

int runCollectionTest(Window &window,const QString &output) {
    if (!QDir().mkpath(output)) return 110;
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!tabs || !projects) return 111;
    tabs->setCurrentIndex(1);
    if (!await([&]{return window.loaded() && projects->model()->rowCount()==3;})) return 112;
    int row=-1;
    for (int i=0;i<projects->model()->rowCount();++i)
        if (projects->model()->index(i,4).data().toInt()==1) row=i;
    if (row<0) return 113;
    const auto index=projects->model()->index(row,1);
    projects->scrollTo(index);
    const auto point=projects->visualRect(index).center();
    QTest::mouseClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    QTest::mouseDClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    ProjectCard *card=nullptr;
    if (!await([&]{
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->loaded() && card->sourceLoaded();
    })) return 114;
    auto *workspace=card->findChild<QTabWidget*>("workspace_tabs");
    auto *toc=card->findChild<QTableWidget*>("card_source_toc");
    if (!workspace || !toc || toc->rowCount()!=4) return 115;
    workspace->setCurrentIndex(1);
    toc->clearSelection();
    if (!exercise(window,card,output,true) || toc->rowCount()!=4) return 116;
    if (!exercise(window,card,output,false) || !await([&]{return toc->rowCount()==6;})) return 117;
    card->reject();
    if (!await([&]{return !window.findChild<QDialog*>("project_card");})) return 118;
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 119;
    result.write("PASS real Qt collection start, cooperative cancel, confirmed commit and refreshed TOC\n");
    return 0;
}
