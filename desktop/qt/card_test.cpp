#include "project_card.h"
#include "window.h"
#include <QApplication>
#include <QDir>
#include <QElapsedTimer>
#include <QTest>
#include <QTabBar>
#include <QHeaderView>
#include <QPushButton>
#include <functional>

namespace {
bool waitFor(const std::function<bool()> &predicate) {
    QElapsedTimer clock;
    clock.start();
    while (!predicate() && clock.elapsed() < 15000) QTest::qWait(25);
    return predicate();
}
bool click(QTableView *view, int row, int col = 0, bool twice = false) {
    const auto index = view->model()->index(row, col);
    if (!index.isValid()) return false;
    view->scrollTo(index);
    const auto point = view->visualRect(index).center();
    if (twice) QTest::mouseDClick(view->viewport(), Qt::LeftButton, Qt::NoModifier, point);
    else QTest::mouseClick(view->viewport(), Qt::LeftButton, Qt::NoModifier, point);
    return true;
}
bool shot(ProjectCard *card, const QString &out, const QString &name) {
    QTest::qWait(100);
    return card->grab().save(QDir(out).filePath(name + ".png"));
}
}

int runCardTest(Window &window, const QString &output) {
    if (!QDir().mkpath(output)) return 30;
    auto *tabs = window.findChild<QTabWidget*>("main_tabs");
    auto *projects = window.findChild<QTableView*>("projects_table");
    if (!tabs || !projects) return 31;
    QTest::mouseClick(tabs->tabBar(), Qt::LeftButton, Qt::NoModifier, tabs->tabBar()->tabRect(1).center());
    if (!waitFor([&] { return window.loaded() && projects->model()->rowCount() == 3; })) return 32;
    int row = -1;
    for (int i = 0; i < projects->model()->rowCount(); ++i)
        if (projects->model()->index(i, 4).data().toInt() == 900001) row = i;
    if (row < 0 || !click(projects, row, 1) || !click(projects, row, 1, true)) return 33;
    ProjectCard *card = nullptr;
    if (!waitFor([&] {
        card = window.findChild<QDialog*>("project_card") ?
               static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card")) : nullptr;
        return card && card->isVisible() && card->loaded() && card->sourceLoaded();
    })) return 34;
    if (!card->isModal()) return 35;
    auto *cardTabs = card->findChild<QTabWidget*>("card_tabs");
    auto *workspace = card->findChild<QTabWidget*>("workspace_tabs");
    auto *sources = card->findChild<QTableWidget*>("card_sources");
    auto *rulate = card->findChild<QTableWidget*>("card_rulate");
    auto *toc = card->findChild<QTableWidget*>("card_source_toc");
    if (!cardTabs || !workspace || !sources || !rulate || !toc ||
        cardTabs->count() != 8 || workspace->count() != 2 || sources->rowCount() != 2 ||
        rulate->rowCount() != 2 || toc->rowCount() != 3 || !rulate->item(0,4) ||
        rulate->item(0,4)->text() != "#2, #4") return 36;
    const QStringList labels{"Проект","Реклама","Статистика","Задачи","Глоссарий","Единообразие","Перепроверка","Логи"};
    for (int i = 0; i < labels.size(); ++i) if (cardTabs->tabText(i) != labels[i]) return 37;
    if (!shot(card, output, "card_00_project_rulate")) return 38;
    QTest::mouseClick(workspace->tabBar(), Qt::LeftButton, Qt::NoModifier, workspace->tabBar()->tabRect(1).center());
    if (workspace->currentIndex() != 1 || !shot(card, output, "card_01_project_source")) return 39;
    if (!click(sources, 1) || !waitFor([&] { return card->sourceLoaded() && toc->rowCount() == 1; }) ||
        toc->item(0,0)->text() != "7" || rulate->item(0,4)->text() != "—") return 40;
    if (!shot(card, output, "card_02_secondary_source")) return 41;
    if (!click(sources, 0) || !click(sources, 1) || !click(sources, 0) ||
        !waitFor([&] { return card->sourceLoaded() && toc->rowCount() == 3; }) ||
        toc->item(0,0)->text() != "2" || rulate->item(0,4)->text() != "#2, #4") return 42;
    QTest::mouseClick(cardTabs->tabBar(), Qt::LeftButton, Qt::NoModifier, cardTabs->tabBar()->tabRect(4).center());
    auto *glossary = card->findChild<QTableWidget*>("card_glossary_table");
    auto *page = card->findChild<QLabel*>("glossary_page_info");
    auto *next = card->findChild<QPushButton*>("glossary_next");
    auto *first = card->findChild<QPushButton*>("glossary_first");
    if (cardTabs->currentIndex() != 4 || !glossary || !page || !next || !first ||
        glossary->editTriggers() != QAbstractItemView::NoEditTriggers) return 44;
    if (glossary->rowCount() == 1) {
        if (glossary->item(0,0)->text() != "甲" || glossary->item(0,1)->text() != "Первый" ||
            next->isEnabled() || first->isEnabled()) return 45;
    } else {
        if (glossary->rowCount() != 100 || !page->text().contains("Всего: 105") ||
            glossary->item(0,0)->text() != "词000" || !next->isEnabled()) return 46;
        QTest::mouseClick(next, Qt::LeftButton);
        if (glossary->rowCount() != 5 || glossary->item(0,0)->text() != "词100" ||
            next->isEnabled() || !first->isEnabled()) return 47;
        QTest::mouseClick(first, Qt::LeftButton);
        auto *header = glossary->horizontalHeader();
        QTest::mouseClick(header->viewport(), Qt::LeftButton, Qt::NoModifier,
            QPoint(header->sectionViewportPosition(1)+header->sectionSize(1)/2, header->height()/2));
        if (glossary->rowCount() != 100 || glossary->item(0,0)->text() != "词104") return 48;
    }
    if (!shot(card, output, "card_06_tab_4")) return 49;
    card->reject();
    if (!waitFor([&] { return window.findChild<QDialog*>("project_card") == nullptr; })) return 43;
    return 0;
}
