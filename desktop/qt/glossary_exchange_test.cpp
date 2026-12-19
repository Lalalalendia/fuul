#include "project_card.h"
#include <QApplication>
#include <QAbstractButton>
#include <QPushButton>
#include <QComboBox>
#include <QDialogButtonBox>
#include <QDir>
#include <QElapsedTimer>
#include <QLineEdit>
#include <QMessageBox>
#include <QTest>
#include <QTimer>
#include <functional>

namespace {
bool waitFor(const std::function<bool()> &condition) {
    QElapsedTimer clock;
    clock.start();
    while (!condition() && clock.elapsed()<20000) QTest::qWait(25);
    return condition();
}

bool exchange(ProjectCard &card,const char *buttonName,const QString &path,
              bool importing,bool merge,bool approve,bool expectWarning=false) {
    auto *button=card.findChild<QPushButton*>(buttonName);
    if (!button || !button->isEnabled()) return false;
    bool entered=false, answered=false;
    QTimer monitor;
    monitor.setInterval(40);
    QObject::connect(&monitor,&QTimer::timeout,&card,[&]{
        auto *modal=QApplication::activeModalWidget();
        auto *dialog=qobject_cast<QDialog*>(modal);
        if (!dialog) return;
        const auto name=importing?"glossary_import_options":"glossary_export_options";
        if (!entered && dialog->objectName()==name) {
            auto *edit=dialog->findChild<QLineEdit*>("glossary_exchange_path");
            auto *box=dialog->findChild<QDialogButtonBox*>("glossary_exchange_buttons");
            auto *mode=dialog->findChild<QComboBox*>("glossary_exchange_mode");
            if (!edit || !box || !mode) { dialog->reject(); return; }
            edit->setText(path);
            mode->setCurrentIndex(merge?1:0);
            entered=true;
            box->button(QDialogButtonBox::Ok)->click();
        } else if (entered && !answered) {
            auto *box=qobject_cast<QMessageBox*>(modal);
            if (!box) return;
            if (expectWarning && box->standardButtons().testFlag(QMessageBox::Ok)) {
                answered=true;
                box->button(QMessageBox::Ok)->click();
            } else if (!expectWarning && box->standardButtons().testFlag(QMessageBox::Yes)
                       && box->standardButtons().testFlag(QMessageBox::No)) {
                answered=true;
                box->button(approve?QMessageBox::Yes:QMessageBox::No)->click();
            } else {
                box->reject();
            }
        }
    });
    monitor.start();
    button->click();
    monitor.stop();
    return entered && ((importing||expectWarning)?answered:true);
}

bool term(QTableWidget &table,const QString &source,const QString &translation) {
    for (int row=0;row<table.rowCount();++row)
        if (table.item(row,0)->text()==source && table.item(row,1)->text()==translation) return true;
    return false;
}
}

int exerciseGlossaryExchange(ProjectCard &card,const QString &root,bool reopen) {
    auto *tabs=card.findChild<QTabWidget*>("card_tabs");
    auto *table=card.findChild<QTableWidget*>("card_glossary_table");
    auto *save=card.findChild<QPushButton*>("glossary_save");
    auto *importButton=card.findChild<QPushButton*>("glossary_import");
    auto *output=card.findChild<QPushButton*>("glossary_export");
    if (!tabs||!table||!save||!importButton||!output) return 155;
    tabs->setCurrentIndex(4);
    if (!waitFor([&]{return card.loaded() && card.sourceLoaded() && importButton->isEnabled();})) return 156;
    const QDir folder(root);
    const auto json=folder.filePath("terms.json");
    const auto txt=folder.filePath("terms.txt");
    const auto duplicate=folder.filePath("duplicate-terms.json");
    if (!reopen) {
        if (table->rowCount()!=1 || !term(*table,"林月","Линь Юэ")) return 157;
        if (!exchange(card,"glossary_import",json,true,false,false)
            || table->rowCount()!=1 || save->isEnabled()) return 158;
        if (!exchange(card,"glossary_import",duplicate,true,false,true,true)
            || table->rowCount()!=1 || save->isEnabled()) return 159;
        if (!exchange(card,"glossary_import",json,true,false,true)
            || table->rowCount()!=2 || !term(*table,"林月","Линь Юэ")
            || !term(*table,"青城","Цинчэн") || !save->isEnabled() || output->isEnabled()) return 160;
        save->click();
        if (!waitFor([&]{return card.loaded() && card.sourceLoaded() && importButton->isEnabled()
            && !save->isEnabled() && output->isEnabled();})) return 161;
        if (!exchange(card,"glossary_import",txt,true,true,true)
            || table->rowCount()!=3 || !term(*table,"林月","Линь Юэ (уточн.)")
            || !term(*table,"剑","меч") || !save->isEnabled()) return 162;
        save->click();
        if (!waitFor([&]{return card.loaded() && card.sourceLoaded() && importButton->isEnabled()
            && !save->isEnabled() && output->isEnabled();})) return 163;
    }
    if (table->rowCount()!=3 || !term(*table,"林月","Линь Юэ (уточн.)")
        || !term(*table,"青城","Цинчэн") || !term(*table,"剑","меч")) return 164;
    if (!reopen) {
        if (!exchange(card,"glossary_export",folder.filePath("export-terms.json"),false,false,true)
            || !exchange(card,"glossary_export",folder.filePath("export-terms.txt"),false,false,true)
            || !exchange(card,"glossary_export",json,false,false,true,true)) return 165;
    }
    return 0;
}
