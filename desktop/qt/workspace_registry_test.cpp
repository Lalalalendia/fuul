#include "workspace_registry_test.h"
#include "rulate_driver_choice.h"
#include <QTemporaryDir>
#include <QFile>
#include <QFileDialog>
#include <QDialogButtonBox>
#include <QFileInfo>
#include "window.h"
#include "project_card.h"
#include <QDir>
#include <QPointer>
#include <QComboBox>
#include <QJsonDocument>
#include <QElapsedTimer>
#include <QLineEdit>
#include <QSpinBox>
#include <QTest>
#include <QApplication>
#include <QMessageBox>
#include <cstdio>
#include <functional>

namespace {
bool waitFor(const std::function<bool()> &condition) {
    QElapsedTimer clock;
    clock.start();
    while (!condition() && clock.elapsed() < 15000) QTest::qWait(25);
    return condition();
}

int rowFor(QTableView *view, int column, const QString &text) {
    for (int row=0; row<view->model()->rowCount(); ++row)
        if (view->model()->index(row,column).data().toString()==text) return row;
    return -1;
}

bool fill(Window &window, const QString &button, const QString &dialogName,
          const QString &url, const QString &text, bool account, bool cancel=false) {
    auto *launch=window.findChild<QPushButton*>(button);
    if (!launch || !launch->isEnabled()) return false;
    bool entered=false;
    // The timer runs in the real modal dialog's event loop.
    QTimer::singleShot(100,&window,[&]{
        auto *dialog=window.findChild<QDialog*>(dialogName);
        if (!dialog) return;
        auto *address=dialog->findChild<QLineEdit*>("registry_url");
        auto *name=dialog->findChild<QLineEdit*>(account?"registry_login":"registry_title");
        auto *box=dialog->findChild<QDialogButtonBox*>("registry_buttons");
        if (!address || !name || !box) { dialog->reject(); return; }
        address->setText(url);
        name->setText(text);
        if (!account) {
            auto *count=dialog->findChild<QSpinBox*>("registry_count");
            if (!count) { dialog->reject(); return; }
            count->setValue(12);
        }
        entered=true;
        QTest::mouseClick(box->button(cancel?QDialogButtonBox::Cancel:QDialogButtonBox::Ok),Qt::LeftButton);
    });
    QTest::mouseClick(launch,Qt::LeftButton);
    return entered;
}

bool driverApprovalContract() {
    // Never launch this test executable. Test only the actual settings helper.
    QTemporaryDir directory;
    if (!directory.isValid()) return false;
    const auto root=QDir(directory.path()).filePath("fuul-native-workspace");
    if (!QDir().mkdir(root)) return false;
#ifdef Q_OS_WIN
    const auto driver=QDir(directory.path()).filePath("fixture-driver.exe");
#else
    const auto driver=QDir(directory.path()).filePath("fixture-driver");
#endif
    QFile file(driver);
    if (!file.open(QIODevice::WriteOnly) || file.write("first")!=5) return false;
    file.close();
    if (!file.setPermissions(QFileDevice::ReadOwner|QFileDevice::WriteOwner|QFileDevice::ExeOwner)) return false;
    if (!approvedRulateDriver(root).isEmpty()
        || rememberRulateDriver(root,"relative-driver")
        || !rememberRulateDriver(root,driver)
        || approvedRulateDriver(root)!=QFileInfo(driver).canonicalFilePath()) return false;
    if (!file.open(QIODevice::WriteOnly|QIODevice::Append) || file.write("changed")!=7) return false;
    file.close();
    if (!approvedRulateDriver(root).isEmpty() || !rememberRulateDriver(root,driver)
        || approvedRulateDriver(root).isEmpty()) return false;
    return file.remove() && approvedRulateDriver(root).isEmpty();
}

bool openAccounts(Window &window) {
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    if (!tabs) return false;
    tabs->setCurrentIndex(1);
    auto *add=window.findChild<QPushButton*>("add_button");
    return add && waitFor([&]{return window.loaded() && window.fixtureWritable() && add->isEnabled();});
}

bool monitorSettingsContract(Window &window) {
    auto *launch=window.findChild<QPushButton*>("source_monitor_button");
    if (!launch || !launch->isEnabled()) return false;
    bool initial=false, reopened=false;
    const auto settings=QDir(qEnvironmentVariable("FULL_CYCLE_DATA_DIR")).filePath(".fuul-source-monitor-ui.json");
    QTimer::singleShot(100,&window,[&]{
        auto *dialog=window.findChild<QDialog*>("source_monitor_settings");
        if (!dialog) return;
        auto *enabled=dialog->findChild<QCheckBox*>("source_monitor_enabled");
        auto *hours=dialog->findChild<QComboBox*>("source_monitor_hours");
        if (!enabled || !hours) { dialog->reject(); return; }
        initial=!enabled->isChecked() && hours->currentData().toInt()==6;
        enabled->setChecked(false); // CI must never enable external requests.
        hours->setCurrentIndex(hours->findData(12));
        dialog->accept();
    });
    QTest::mouseClick(launch,Qt::LeftButton);
    QFile file(settings);
    if (!initial || !file.open(QIODevice::ReadOnly)) return false;
    const auto saved=QJsonDocument::fromJson(file.readAll()).object();
    file.close();
    if (saved["version"]!=1 || saved["enabled"]!=false || saved["hours"]!=12) return false;
    QTimer::singleShot(100,&window,[&]{
        auto *dialog=window.findChild<QDialog*>("source_monitor_settings");
        if (!dialog) return;
        auto *enabled=dialog->findChild<QCheckBox*>("source_monitor_enabled");
        auto *hours=dialog->findChild<QComboBox*>("source_monitor_hours");
        reopened=enabled && hours && !enabled->isChecked() && hours->currentData().toInt()==12;
        dialog->reject();
    });
    QTest::mouseClick(launch,Qt::LeftButton);
    if (reopened) std::puts("PASS source monitor settings opt-in remains off, interval saved and reopened");
    return reopened;
}

bool selectNewAccount(Window &window,QTableView *accounts,QTableView *projects,int books) {
    const int row=rowFor(accounts,1,"reference-new");
    if (row<0) return false;
    accounts->selectRow(row);
    return waitFor([&]{return window.loaded() && projects->isEnabled()
        && projects->model()->rowCount()==books;});
}
}

namespace {
bool catalogContract(Window &window) {
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *table=window.findChild<QTableView*>("book_catalog_table");
    auto *search=window.findChild<QLineEdit*>("book_catalog_search");
    auto *stage=window.findChild<QComboBox*>("book_catalog_stage");
    auto *refresh=window.findChild<QPushButton*>("book_catalog_refresh");
    auto *open=window.findChild<QPushButton*>("book_catalog_open");
    auto *exportButton=window.findChild<QPushButton*>("book_catalog_export");
    if (!tabs || !table || !search || !stage || !refresh || !open || !exportButton) return false;
    tabs->setCurrentIndex(0);
    if (!waitFor([&]{return refresh->isEnabled() && exportButton->isEnabled()
        && rowFor(table,0,"Новый проект")>=0;})) return false;
    const auto all=table->model()->rowCount();
    search->setText("900005");
    if (table->model()->rowCount()!=1 || table->model()->index(0,0).data().toString()!="Новый проект")
        return false;
    table->selectRow(0);
    if (!open->isEnabled()) return false;
    stage->setCurrentIndex(stage->findData("excluded"));
    if (table->model()->rowCount()!=0 || open->isEnabled()) return false;
    stage->setCurrentIndex(stage->findData("all"));
    search->clear();
    const bool restored=table->model()->rowCount()==all;
    if (!restored) return false;
    auto *change=window.findChild<QPushButton*>("book_catalog_change_stage");
    search->setText("900005");
    table->selectRow(0);
    if (!change || !change->isEnabled()) return false;
    const auto setStage=[&](const QString &target) {
        QTimer timer;
        timer.setInterval(30);
        QObject::connect(&timer,&QTimer::timeout,&window,[&]{
            auto *dialog=window.findChild<QDialog*>("book_catalog_change_stage_dialog");
            if (!dialog || !dialog->isVisible()) return;
            auto *combo=dialog->findChild<QComboBox*>("book_catalog_new_stage");
            if (!combo) { dialog->reject(); return; }
            combo->setCurrentIndex(combo->findData(target));
            dialog->accept();
        });
        timer.start();
        change->click();
        timer.stop();
    };
    setStage("selected");
    if (!waitFor([&]{return window.loaded() && table->model()->rowCount()==1
        && table->model()->index(0,2).data().toString()=="Отобрана";})) return false;
    table->selectRow(0);
    if (!change->isEnabled()) return false;
    setStage("active");
    if (!waitFor([&]{return window.loaded() && table->model()->rowCount()==1
        && table->model()->index(0,2).data().toString()=="Активная";})) return false;
    search->clear();
    tabs->setCurrentIndex(1);
    std::puts("PASS native Books catalog, identity search, filter and persisted funnel stage");
    return true;
}

bool accountReportsContract(Window &window) {
    auto *stats=window.findChild<QPushButton*>("statistics_button");
    auto *exportButton=window.findChild<QPushButton*>("export_account_metadata_button");
    auto *active=window.findChild<QCheckBox*>("project_filter_active");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!stats || !exportButton || !active || !projects) {
        std::fputs("account reports: missing controls\n",stderr); return false;
    }
    active->setChecked(false);
    if (!waitFor([&]{return window.loaded() && projects->model()->rowCount()==0
        && stats->isEnabled() && exportButton->isEnabled();})) {
        std::fprintf(stderr,"account reports: filter or enable state, rows=%d, stats=%d, export=%d\n",
            projects->model()->rowCount(),int(stats->isEnabled()),int(exportButton->isEnabled())); return false;
    }
    bool statsOk=false;
    QTimer inspect;
    inspect.setInterval(30);
    QObject::connect(&inspect,&QTimer::timeout,&window,[&]{
        if (auto *dialog=window.findChild<QDialog*>("account_statistics_dialog")) {
            auto *table=dialog->findChild<QTableView*>("account_statistics_table");
            statsOk=table && table->model()->rowCount()==1
                && table->model()->index(0,1).data().toLongLong()==900005
                && table->model()->index(0,2).data().toString()=="—";
            if (!statsOk) std::fprintf(stderr,"account reports: unexpected stats rows=%d\n",table?table->model()->rowCount():-1);
            dialog->reject();
        } else if (auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget())) {
            std::fprintf(stderr,"account reports: statistics error %s\n",qPrintable(box->text()));
            box->reject();
        }
    });
    inspect.start();
    stats->click();
    inspect.stop();
    if (!statsOk) { std::fputs("account reports: stats action not confirmed\n",stderr); return false; }
    std::puts("PASS account statistics dialog");

    QTemporaryDir directory;
    if (!directory.isValid()) return false;
    const auto path=directory.filePath("account.json");
    bool chosen=false,receipt=false;
    QTimer save;
    save.setInterval(30);
    QObject::connect(&save,&QTimer::timeout,&window,[&]{
        if (!chosen) {
            if (auto *dialog=window.findChild<QFileDialog*>("account_metadata_destination")) {
                if (!dialog->isVisible()) return;
                // Use the real save control, including QFileDialog validation.
                auto *box=dialog->findChild<QDialogButtonBox*>();
                auto *button=box?box->button(QDialogButtonBox::Save):nullptr;
                if (!button) { dialog->reject(); return; }
                dialog->setDirectory(directory.path());
                auto *name=dialog->findChild<QLineEdit*>("fileNameEdit");
                if (!name) { dialog->reject(); return; }
                name->setText(QDir::toNativeSeparators(path));
                if (!button->isEnabled()) return;
                chosen=true;
                button->click();
            }
        } else if (auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget())) {
            receipt=box->windowTitle()=="Экспорт метаданных" && box->text().endsWith(path,Qt::CaseInsensitive);
            if (!receipt) std::fprintf(stderr,"account reports: expected path %s\n",qPrintable(path));
            if (!receipt) std::fprintf(stderr,"account reports: export error %s\n",qPrintable(box->text()));
            if (auto *ok=box->button(QMessageBox::Ok)) ok->click();
            else box->reject();
        }
    });
    save.start();
    exportButton->click();
    save.stop();
    QFile file(path);
    if (!chosen || !receipt || !file.open(QIODevice::ReadOnly)) {
        std::fprintf(stderr,"account reports: export chosen=%d receipt=%d file=%d\n",int(chosen),int(receipt),int(file.exists())); return false;
    }
    const auto data=QJsonDocument::fromJson(file.readAll()).object();
    const auto books=data["books"].toArray();
    const bool valid=data["format"]=="rulate_account_metadata" && books.size()==1
        && books.at(0).toObject()["rulate_book_id"].toInteger()==900005
        && data["books_with_incomplete_toc"].toInteger()==1;
    active->setChecked(true);
    if (valid) std::puts("PASS account statistics and metadata export ignore project filters");
    else std::fputs("account reports: exported JSON contract failed\n",stderr);
    const bool restored=waitFor([&]{return window.loaded() && projects->model()->rowCount()==1;});
    if (!restored) std::fputs("account reports: filter restore failed\n",stderr);
    return valid && restored;
}
}

int runWorkspaceRegistryTest(Window &window) {
    if (!driverApprovalContract()) return 115;
    if (!openAccounts(window)) return 101;
    if (!monitorSettingsContract(window)) return 116;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    auto *status=window.findChild<QLabel*>("status");
    if (!accounts || !projects || !status) return 102;
    const auto rejected=[&]{return status->text().startsWith("Не сохранено:");};
    const auto accountButton="add_button", accountDialog="local_account_dialog";
    if (!fill(window,accountButton,accountDialog,"https://tl.rulate.ru/users/900000003","reference-new",true,true)
        || accounts->model()->rowCount()!=2) return 103;
    if (!fill(window,accountButton,accountDialog,"https://tl.rulate.ru/users/900000001","reference-new",true)
        || !waitFor(rejected) || accounts->model()->rowCount()!=2) return 104;
    if (!fill(window,accountButton,accountDialog,"https://tl.rulate.ru/users/900000003","reference-new",true)
        || !waitFor([&]{return window.loaded() && accounts->model()->rowCount()==3
            && projects->isEnabled() && projects->model()->rowCount()==0;})) return 105;
    const int owner=rowFor(accounts,1,"reference-new");
    if (owner<0 || accounts->selectionModel()->selectedRows(0).size()!=1
        || accounts->selectionModel()->selectedRows(0).front().row()!=owner
        || accounts->model()->index(owner,3).data().toString()!="Не входили") return 106;
    auto *authorize=window.findChild<QPushButton*>("authorize_button");
    if (!authorize || !authorize->isEnabled()) return 110;
    bool cancelled=false;
    QTimer::singleShot(100,&window,[&]{
        auto *dialog=window.findChild<QDialog*>("rulate_auth_dialog");
        if (!dialog) return;
        cancelled=true;
        dialog->reject();
    });
    QTest::mouseClick(authorize,Qt::LeftButton);
    if (!cancelled || accounts->model()->index(owner,3).data().toString()!="Не входили") return 114;
    const auto projectButton="add_project_button", projectDialog="local_project_dialog";
    if (!fill(window,projectButton,projectDialog,"https://tl.rulate.ru/book/900001","Duplicate",false)
        || !waitFor(rejected) || projects->model()->rowCount()!=0) return 107;
    if (!fill(window,projectButton,projectDialog,"https://tl.rulate.ru/book/900005","Новый проект",false)
        || !waitFor([&]{return window.loaded() && projects->isEnabled() && projects->model()->rowCount()==1;})) return 108;
    if (projects->model()->index(0,4).data().toInt()!=900005
        || projects->model()->index(0,1).data().toString()!="Новый проект"
        || accounts->model()->index(owner,2).data().toInt()!=1) return 109;
    if (!accountReportsContract(window)) return 199;
    if (!catalogContract(window)) return 200;
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *scopes=window.findChild<QComboBox*>("linked_network_scope");
    auto *table=window.findChild<QTableWidget*>("linked_network_books");
    auto *refresh=window.findChild<QPushButton*>("linked_network_refresh");
    auto *calculate=window.findChild<QPushButton*>("linked_network_calculate");
    if (!tabs || !scopes || !table || !refresh || !calculate) return 201;
    tabs->setCurrentIndex(3);
    if (!waitFor([&]{return refresh->isEnabled() && scopes->count()>=3;})) return 202;
    const auto ownerIndex=scopes->findText("reference-new");
    if (ownerIndex<0) return 203;
    scopes->setCurrentIndex(ownerIndex);
    if (!waitFor([&]{return table->rowCount()==1 && table->item(0,0)->text()=="900005";})
        || calculate->isEnabled()) return 204;
    if (table->item(0,2)->text()!="Не проверено") return 205;
    tabs->setCurrentIndex(1);
    std::puts("PASS linked-network local account scope and unknown snapshot");
    return 0;
}

int runWorkspaceMonitorFlagTest(Window &window, bool reopen) {
    if (!openAccounts(window)) return 117;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!accounts || !projects) return 118;
    if (!waitFor([&]{return rowFor(accounts,1,"reference-new")>=0;})) return 118;
    accounts->selectionModel()->select(accounts->model()->index(rowFor(accounts,1,"reference-new"),0),
        QItemSelectionModel::ClearAndSelect|QItemSelectionModel::Rows);
    const auto selectedProject=[&]{
        for (int i=0;i<projects->model()->rowCount();++i)
            if (projects->model()->index(i,4).data().toLongLong()==900005) return i;
        return -1;
    };
    if (!waitFor([&]{
        const auto owners=accounts->selectionModel()->selectedRows(0);
        return window.loaded() && projects->isEnabled() && owners.size()==1
            && accounts->model()->index(owners.front().row(),1).data().toString()=="reference-new"
            && selectedProject()>=0;
    })) {
        std::fprintf(stderr,"monitor fixture selection: %d accounts, %d project rows\n",
            accounts->model()->rowCount(),projects->model()->rowCount());
        return 118;
    }
    const auto index=projects->model()->index(selectedProject(),1);
    if (!QMetaObject::invokeMethod(projects,"doubleClicked",Qt::DirectConnection,Q_ARG(QModelIndex,index))) return 119;
    ProjectCard *card=nullptr;
    if (!waitFor([&]{
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->isVisible() && card->loaded() && card->sourceLoaded();
    })) return 140;
    auto *sources=card->findChild<QTableWidget*>("card_sources");
    if (!sources) return 141;
    const auto monitorRow=[&]{
        for (int i=0;i<sources->rowCount();++i)
            if (sources->item(i,0)->text()=="https://101kks.com/book/123.html") return i;
        return -1;
    };
    const int row=monitorRow();
    if (row<0) return 142;
    sources->selectRow(row);
    const auto ready=[&]{
        const int i=monitorRow();
        return i>=0 && card->loaded() && card->sourceLoaded() && window.loaded()
            && window.fixtureWritable() && sources->item(i,2)->flags().testFlag(Qt::ItemIsUserCheckable);
    };
    if (!waitFor(ready)) return 143;
    if (sources->item(monitorRow(),2)->checkState()!=(reopen?Qt::Unchecked:Qt::Checked)) return 144;
    for (int i=0;i<sources->rowCount();++i)
        if (sources->item(i,0)->text().endsWith("fixture-original.txt")
            && sources->item(i,2)->flags().testFlag(Qt::ItemIsUserCheckable)) return 145;
    // Drive the actual checkbox itemChanged path, including the bridge and reload.
    sources->item(monitorRow(),2)->setCheckState(reopen?Qt::Checked:Qt::Unchecked);
    if (!waitFor([&]{
        return ready() && sources->item(monitorRow(),2)->checkState()==(reopen?Qt::Checked:Qt::Unchecked);
    })) {
        const int i=monitorRow();
        auto *label=card->findChild<QLabel*>("card_status");
        std::fprintf(stderr,"monitor readback: reopen=%d window=%d writer=%d card=%d source=%d row=%d ready=%d check=%d status=%s\n",
            int(reopen),int(window.loaded()),int(window.fixtureWritable()),int(card->loaded()),
            int(card->sourceLoaded()),i,int(ready()),i>=0?int(sources->item(i,2)->checkState()):-1,
            label?qPrintable(label->text()):"(no status)");
        return 146;
    }
    card->reject();
    if (!waitFor([&]{return !window.findChild<QDialog*>("project_card");})) return 147;
    std::puts(reopen?"PASS monitor flag reenabled after restart":"PASS monitor flag disabled through project card");
    return 0;
}

int runWorkspaceRegistryReopen(Window &window) {
    if (!openAccounts(window)) return 111;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!accounts || !projects || !selectNewAccount(window,accounts,projects,1)) return 112;
    return projects->model()->index(0,4).data().toInt()==900005
        && projects->model()->index(0,1).data().toString()=="Новый проект" ? 0 : 113;
}


namespace {
bool fillImport(ProjectCard &card, const QString &path, bool confirm) {
    auto *launch=card.findChild<QPushButton*>("card_import_source_file");
    if (!launch || !launch->isEnabled()) return false;
    bool entered=false, reviewed=false;
    // Both dialogs are the actual product forms, with scripted input only.
    QTimer::singleShot(100,&card,[&] {
        auto *dialog=card.findChild<QDialog*>("source_file_options");
        if (!dialog) return;
        auto *file=dialog->findChild<QLineEdit*>("source_file_path");
        auto *buttons=dialog->findChild<QDialogButtonBox*>("source_file_buttons");
        if (!file || !buttons) { dialog->reject(); return; }
        file->setText(path);
        entered=true;
        QTest::mouseClick(buttons->button(QDialogButtonBox::Ok),Qt::LeftButton);
    });
    QTimer review;
    review.setInterval(50);
    QObject::connect(&review,&QTimer::timeout,&card,[&] {
        auto *dialog=card.findChild<QDialog*>("source_file_preview");
        if (!dialog) return;
        auto *table=dialog->findChild<QTableWidget*>("source_preview_toc");
        auto *buttons=dialog->findChild<QDialogButtonBox*>("source_preview_buttons");
        if (!table || !buttons || table->rowCount()!=2) { dialog->reject(); return; }
        reviewed=true;
        review.stop();
        QTest::mouseClick(buttons->button(confirm?QDialogButtonBox::Ok:QDialogButtonBox::Cancel),Qt::LeftButton);
    });
    review.start();
    QTest::mouseClick(launch,Qt::LeftButton);
    review.stop();
    return entered && reviewed;
}

bool selectFile(ProjectCard &card, QTableWidget *sources, QTableWidget *toc, const QString &ending) {
    for (int row=0; row<sources->rowCount(); ++row) {
        if (sources->item(row,0)->text().endsWith(ending)) {
            sources->selectRow(row);
            return waitFor([&] { return card.sourceLoaded() && toc->rowCount()==2; });
        }
    }
    return false;
}
}

int runWorkspaceSourceTest(Window &window, const QString &root, bool reopen) {
    if (!openAccounts(window)) return 121;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!accounts || !projects || !selectNewAccount(window,accounts,projects,1)) return 122;
    const auto index=projects->model()->index(0,1);
    if (!QMetaObject::invokeMethod(projects,"doubleClicked",Qt::DirectConnection,Q_ARG(QModelIndex,index))) return 123;
    ProjectCard *card=nullptr;
    if (!waitFor([&] {
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->isVisible() && card->loaded();
    })) return 124;
    auto *sources=card->findChild<QTableWidget*>("card_sources");
    auto *toc=card->findChild<QTableWidget*>("card_source_toc");
    auto *tabs=card->findChild<QTabWidget*>("workspace_tabs");
    auto *launch=card->findChild<QPushButton*>("card_import_source_file");
    if (!sources || !toc || !tabs || !launch) return 125;
    tabs->setCurrentIndex(1);
    if (!reopen) {
        if (sources->rowCount()!=0 || !waitFor([&]{return launch->isEnabled();})) return 126;
        const auto txt=QDir(root).filePath("fixture-original.txt");
        const auto epub=QDir(root).filePath("fixture-original.epub");
        if (!fillImport(*card,txt,false) || sources->rowCount()!=0) return 127;
        if (!fillImport(*card,txt,true) ||
            !waitFor([&]{return card->loaded() && card->sourceLoaded() && sources->rowCount()==1 && toc->rowCount()==2;})) return 128;
        if (!waitFor([&]{return window.loaded() && launch->isEnabled();})) return 129;
        if (!fillImport(*card,txt,true) ||
            !waitFor([&]{return card->loaded() && launch->isEnabled();}) ||
            sources->rowCount()!=1 || toc->rowCount()!=2) return 136;
        if (!fillImport(*card,epub,true) ||
            !waitFor([&]{return card->loaded() && card->sourceLoaded() && sources->rowCount()==2;})) return 130;
    }
    if (sources->rowCount()!=2 || !selectFile(*card,sources,toc,"fixture-original.txt")) return 131;
    if (!toc->item(0,1)->text().contains("Chapter 1")) return 132;
    if (reopen) {
        auto *exportButton=card->findChild<QPushButton*>("card_export_source");
        if (!exportButton || !exportButton->isEnabled()) return 137;
        const auto output=QDir(root).filePath("fixture-source-export.zip");
        bool entered=false;
        QTimer::singleShot(100,card,[&]{
            auto *dialog=card->findChild<QDialog*>("chapter_exchange_options");
            if (!dialog) return;
            auto *path=dialog->findChild<QLineEdit*>("chapter_exchange_path");
            auto *buttons=dialog->findChild<QDialogButtonBox*>("chapter_exchange_buttons");
            if (!path || !buttons) { dialog->reject(); return; }
            path->setText(output);
            entered=true;
            buttons->button(QDialogButtonBox::Ok)->click();
        });
        exportButton->click();
        if (!entered || !QFileInfo(output).isFile()) {
            const auto *status=card->findChild<QLabel*>("card_status");
            const auto message=status?status->text().toUtf8():QByteArray("missing card status");
            const auto diagnostic=status?status->property("exchange_diagnostic").toString().toUtf8():QByteArray();
            std::fprintf(stderr,"source export: entered=%d exists=%d status=%s bridge=%s\n",
                         int(entered),int(QFileInfo(output).isFile()),message.constData(),diagnostic.constData());
            return 138;
        }
    }
    if (!selectFile(*card,sources,toc,"fixture-original.epub")) return 133;
    if (!toc->item(1,1)->text().contains("Chapter 2")) return 134;
    card->reject();
    return waitFor([&]{return !window.findChild<QDialog*>("project_card");})?0:135;
}


int exerciseGlossaryExchange(ProjectCard &card, const QString &root, bool reopen);
int exerciseGlossaryGeneration(ProjectCard &card);
int exerciseWorkspacePublication(ProjectCard &card,const QString &root);

int runWorkspaceGlossaryTest(Window &window,const QString &root,bool reopen,bool generation,bool publication) {
    if (!openAccounts(window)) return 151;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!accounts || !projects || !selectNewAccount(window,accounts,projects,1)) return 152;
    const auto index=projects->model()->index(0,1);
    if (!QMetaObject::invokeMethod(projects,"doubleClicked",Qt::DirectConnection,Q_ARG(QModelIndex,index))) return 153;
    ProjectCard *card=nullptr;
    if (!waitFor([&]{
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->isVisible() && card->loaded() && card->sourceLoaded();
    })) return 154;
    int result=0;
    if (publication) {
        auto *sources=card->findChild<QTableWidget*>("card_sources");
        auto *toc=card->findChild<QTableWidget*>("card_source_toc");
        if (!sources || !toc || !selectFile(*card,sources,toc,"fixture-original.txt")) result=181;
        else result=exerciseWorkspacePublication(*card,root);
    } else result=generation?exerciseGlossaryGeneration(*card):exerciseGlossaryExchange(*card,root,reopen);
    card->reject();
    return result;
}

int runWorkspaceAutomationRecoveryTest(Window &window) {
    if (!openAccounts(window)) return 191;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!accounts || !projects || !selectNewAccount(window,accounts,projects,1)) return 192;
    auto *launch=window.findChild<QPushButton*>("auto_mode_button");
    if (!launch || !waitFor([&]{return launch->isEnabled() && window.liveBatchPilot();})) return 193;
    int stage=0;
    bool passed=false;
    QTimer monitor;
    monitor.setInterval(50);
    QObject::connect(&monitor,&QTimer::timeout,&window,[&]{
        auto *modal=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!modal) return;
        if (stage==0 && modal->objectName()=="native_auto_manager") {
            auto *recover=modal->findChild<QPushButton*>("native_auto_recover_batch");
            auto *translate=modal->findChild<QPushButton*>("native_auto_prepare_translation");
            auto *publish=modal->findChild<QPushButton*>("native_auto_run");
            auto *cancel=modal->findChild<QPushButton*>("native_auto_cancel");
            if (!recover || !translate || !publish || !cancel || !recover->isEnabled()
                || translate->isEnabled() || publish->isEnabled() || cancel->isEnabled()) {
                modal->reject(); return;
            }
            stage=1;
            recover->click();
        } else if (stage==1 && modal->objectName()=="batch_recovery_menu") {
            auto *menu=qobject_cast<QMessageBox*>(modal);
            auto *retire=modal->findChild<QPushButton*>("batch_recover_retire");
            auto *import=modal->findChild<QPushButton*>("batch_recover_completed");
            if (!menu || !retire || !retire->isEnabled() || !import || import->isEnabled()) {
                modal->reject(); stage=-1; return;
            }
            stage=2;
            // Do not execute any retirement, recovery or external request.
            menu->button(QMessageBox::Cancel)->click();
        } else if ((stage==2 || stage==-1) && modal->objectName()=="native_auto_manager") {
            passed=stage==2;
            monitor.stop();
            modal->reject();
        }
    });
    monitor.start();
    launch->click();
    monitor.stop();
    return passed && window.collectionIdle()?0:194;
}
