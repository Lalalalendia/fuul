#include "window.h"
#include <QApplication>
#include <QDir>
#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonDocument>
#include <QFile>
#include <QCryptographicHash>
#include <QSplitter>
#include <QTabBar>
#include <QTest>
#include <QHeaderView>
#include <QMenu>
#include <QContextMenuEvent>
#include <functional>
#include <QGuiApplication>
#include <QStyle>
#include <QScreen>

namespace {
bool waitFor(const std::function<bool()> &condition) {
    QElapsedTimer clock;
    clock.start();
    while (!condition() && clock.elapsed() < 15000) QTest::qWait(25);
    return condition();
}
bool screenshot(Window &window, const QString &name, const QString &out, QJsonArray &screens) {
    QTest::qWait(100);
    const auto path = QDir(out).filePath(name + ".png");
    if (!window.grab().save(path)) return false;
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly)) return false;
    screens.append(QJsonObject{{"name", name}, {"size", QJsonArray{window.width(), window.height()}},
        {"sha256", QString::fromLatin1(QCryptographicHash::hash(file.readAll(), QCryptographicHash::Sha256).toHex())}});
    return true;
}
bool clickRow(QTableView *view, int row) {
    if (row >= view->model()->rowCount()) return false;
    const auto index = view->model()->index(row, 1);
    QTest::mouseClick(view->viewport(), Qt::LeftButton, Qt::NoModifier, view->visualRect(index).center());
    return true;
}
bool accountStatusFits(QTableView *accounts) {
    const int margin = accounts->style()->pixelMetric(QStyle::PM_FocusFrameHMargin, nullptr, accounts) + 1;
    for (int row = 0; row < accounts->model()->rowCount(); ++row) {
        const auto label = accounts->model()->index(row, 3).data().toString();
        if (accounts->columnWidth(3) < accounts->fontMetrics().horizontalAdvance(label) + 2 * margin)
            return false;
    }
    return true;
}

bool sortingAndMenu(QTableView *projects, bool writable) {
    if (!clickRow(projects, 1)) return false;
    const auto selected = projects->selectionModel()->selectedRows(0);
    if (selected.size() != 1) return false;
    const auto id = selected.front().data(Qt::UserRole).toLongLong();
    auto *header = projects->horizontalHeader();
    QTest::mouseClick(header->viewport(), Qt::LeftButton, Qt::NoModifier,
        QPoint(header->sectionViewportPosition(3) + header->sectionSize(3)/2, header->height()/2));
    if (!waitFor([&] {
        return projects->isEnabled() && header->sortIndicatorSection() == 3 &&
            projects->model()->index(0,3).data().toInt() ==
            (header->sortIndicatorOrder() == Qt::AscendingOrder ? 0 : 80);
    })) return false;
    auto after = projects->selectionModel()->selectedRows(0);
    if (after.size() != 1 || after.front().data(Qt::UserRole).toLongLong() != id) return false;
    const QPoint point = projects->visualRect(projects->model()->index(0,1)).center();
    QContextMenuEvent event(QContextMenuEvent::Mouse, point, projects->viewport()->mapToGlobal(point));
    QApplication::sendEvent(projects->viewport(), &event);
    auto *menu = projects->findChild<QMenu*>();
    if (!menu || menu->actions().size() != 1 || menu->actions().front()->text() != "Закрепить" ||
        menu->actions().front()->isEnabled() != writable) return false;
    menu->close();
    header->setSortIndicator(-1, Qt::AscendingOrder);
    if (!waitFor([&] { return projects->isEnabled() &&
        projects->model()->index(0,4).data().toInt() == 900001; })) return false;
    header->setSortIndicator(4, Qt::DescendingOrder);
    return waitFor([&] { return projects->isEnabled() &&
        projects->model()->index(0,4).data().toInt() == 900003; });
}

bool pinBook(Window &window, QTableView *projects, bool pinned) {
    QTest::qWait(50); // dispose of the previous context menu
    int row = -1;
    for (int i = 0; i < projects->model()->rowCount(); ++i) {
        if (projects->model()->index(i, 4).data().toInt() == 900001) row = i;
    }
    if (row < 0) return false;
    const auto index = projects->model()->index(row, 1);
    const auto id = index.data(Qt::UserRole).toLongLong();
    const auto point = projects->visualRect(index).center();
    QContextMenuEvent event(QContextMenuEvent::Mouse, point, projects->viewport()->mapToGlobal(point));
    QApplication::sendEvent(projects->viewport(), &event);
    auto *menu = projects->findChild<QMenu*>();
    if (!menu || menu->actions().size() != 1) return false;
    auto *action = menu->actions().front();
    if (!action->isEnabled() || action->text() != (pinned ? "Закрепить" : "Открепить")) return false;
    action->trigger();
    menu->close();
    return waitFor([&] {
        if (!window.loaded() || !projects->isEnabled() || projects->model()->rowCount() != 3) return false;
        const auto first = projects->model()->index(0, 0);
        if (pinned) return first.data(Qt::UserRole).toLongLong() == id && first.data(Qt::UserRole + 2).toBool();
        return projects->model()->index(0, 4).data().toInt() == 900003 && !first.data(Qt::UserRole + 2).toBool();
    });
}

QJsonArray headers(QTableView *view) {
    QJsonArray values;
    for (int i = 0; i < view->model()->columnCount(); ++i)
        values.append(view->model()->headerData(i, Qt::Horizontal).toString());
    return values;
}
}

int runReferenceTest(Window &window, const QString &output) {
    if (!QDir().mkpath(output)) return 2;
    auto *tabs = window.findChild<QTabWidget*>("main_tabs");
    auto *accounts = window.findChild<QTableView*>("accounts_table");
    auto *projects = window.findChild<QTableView*>("projects_table");
    auto *archive = window.findChild<QCheckBox*>("project_filter_archive");
    if (!tabs || !accounts || !projects || !archive) return 3;
    QJsonArray labels;
    for (int i = 0; i < tabs->count(); ++i) labels.append(tabs->tabText(i));
    if (labels != QJsonArray{"Книги","Аккаунты + проекты","Erolate","Сеть переводов"} ||
        tabs->currentIndex() != 0 || !accounts->isColumnHidden(0) ||
        projects->selectionMode() != QAbstractItemView::ExtendedSelection ||
        headers(projects) != QJsonArray{"ID","Книга","Обложка","Глав","ID на Rulate","Источник","Переведено","Запас","Готовность","Закладки"}) return 4;
    QTest::mouseClick(tabs->tabBar(), Qt::LeftButton, Qt::NoModifier, tabs->tabBar()->tabRect(1).center());
    if (!waitFor([&] { return window.loaded() && projects->model()->rowCount() == 3; })) return 5;
    // Match the Python reference probe's actual click and focus state.
    if (!clickRow(accounts, 0) || !waitFor([&] {
        return window.loaded() && projects->model()->rowCount() == 3 && accountStatusFits(accounts);
    })) return 18;
    QJsonArray screens;
    if (!screenshot(window, "native_04_accounts_fixture", output, screens)) return 6;
    QTest::mouseClick(archive, Qt::LeftButton);
    if (!waitFor([&] { return projects->model()->rowCount() == 2; })) return 7;
    if (!screenshot(window, "native_05_archive_hidden", output, screens)) return 8;
    QTest::mouseClick(archive, Qt::LeftButton);
    if (!waitFor([&] { return projects->model()->rowCount() == 3; })) return 9;
    if (!clickRow(accounts, 1)) return 10;
    if (!waitFor([&] { return window.loaded() && projects->model()->rowCount() == 1; })) return 11;
    if (projects->model()->index(0, 1).data().toString() != "Эталон: второй аккаунт") return 12;
    if (!screenshot(window, "native_06_second_account", output, screens)) return 13;
    if (!clickRow(accounts, 0) || !waitFor([&] { return window.loaded() && projects->model()->rowCount() == 3; })) return 14;
    window.resize(1440,900);
    if (!screenshot(window, "native_07_accounts_wide", output, screens)) return 15;
    if (!sortingAndMenu(projects, window.fixtureWritable())) return 17;
    if (window.fixtureWritable()) {
        if (!pinBook(window, projects, true) || !pinBook(window, projects, false) ||
            !pinBook(window, projects, true)) return 19;
        if (!screenshot(window, "native_08_pinned_fixture", output, screens)) return 20;
    }
    auto *split = window.findChild<QSplitter*>("main_splitter");
    QJsonArray sizes;
    for (auto value : split->sizes()) sizes.append(value);
    QJsonArray checks{"real_account_switch","account_status_fits","archive_filter","header_sort","selection_by_id","clear_sort"};
    checks.append(window.fixtureWritable() ? "fixture_pin_unpin_repin" : "disabled_original_pin_menu");
    QJsonObject result{{"status", window.fixtureWritable() ? "OBSERVED_NATIVE_FIXTURE_WRITE_GUI" : "OBSERVED_NATIVE_READ_ONLY_GUI"}, {"qt", qVersion()},
        {"tabs", labels}, {"headers", headers(projects)}, {"splitter_sizes", sizes}, {"screens", screens},
        {"checks", checks},
        {"dpi", window.screen()->logicalDotsPerInch()}, {"device_pixel_ratio", window.devicePixelRatioF()}};
    QFile json(QDir(output).filePath("native-reference.json"));
    if (!json.open(QIODevice::WriteOnly)) return 16;
    json.write(QJsonDocument(result).toJson());
    return 0;
}
