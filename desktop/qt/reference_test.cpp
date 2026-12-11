#include "window.h"
#include <QDir>
#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonDocument>
#include <QFile>
#include <QCryptographicHash>
#include <QSplitter>
#include <QTabBar>
#include <QTest>
#include <functional>
#include <QGuiApplication>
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
    auto *split = window.findChild<QSplitter*>("main_splitter");
    QJsonArray sizes;
    for (auto value : split->sizes()) sizes.append(value);
    QJsonObject result{{"status", "OBSERVED_NATIVE_READ_ONLY_GUI"}, {"qt", qVersion()},
        {"tabs", labels}, {"headers", headers(projects)}, {"splitter_sizes", sizes}, {"screens", screens},
        {"dpi", window.screen()->logicalDotsPerInch()}, {"device_pixel_ratio", window.devicePixelRatioF()}};
    QFile json(QDir(output).filePath("native-reference.json"));
    if (!json.open(QIODevice::WriteOnly)) return 16;
    json.write(QJsonDocument(result).toJson());
    return 0;
}
