#include "project_card.h"
#include <QApplication>
#include <QDir>
#include <QElapsedTimer>
#include <QLineEdit>
#include <QComboBox>
#include <QPushButton>
#include <QTest>
#include <QTabBar>
#include <QHeaderView>
#include <functional>

namespace {
bool waitFor(const std::function<bool()> &predicate) {
    QElapsedTimer timer;
    timer.start();
    while (!predicate() && timer.elapsed()<30000) {
        QApplication::processEvents();
        QTest::qWait(25);
    }
    return predicate();
}
bool edit(QTableWidget *table,int row,int col,const QString &value) {
    auto *item=table->item(row,col);
    if (!item || !(item->flags()&Qt::ItemIsEditable)) return false;
    if (table->currentRow()!=row || table->currentColumn()!=col ||
        !qobject_cast<QLineEdit*>(QApplication::focusWidget())) {
        table->setCurrentCell(row,col);
        table->editItem(item);
    }
    auto *editor=qobject_cast<QLineEdit*>(QApplication::focusWidget());
    if (!editor) return false;
    editor->setText(value);
    QTest::keyClick(editor,Qt::Key_Return);
    return waitFor([&]{return table->item(row,col)->text()==value;});
}
}

int runGlossaryCardActions(ProjectCard *card,QTabWidget *tabs,const QString &output) {
    tabs->setCurrentIndex(4);
    auto *table=card->findChild<QTableWidget*>("card_glossary_table");
    auto *add=card->findChild<QPushButton*>("glossary_add");
    auto *remove=card->findChild<QPushButton*>("glossary_remove");
    auto *save=card->findChild<QPushButton*>("glossary_save");
    auto *reload=card->findChild<QPushButton*>("glossary_reload");
    auto *next=card->findChild<QPushButton*>("glossary_next");
    auto *first=card->findChild<QPushButton*>("glossary_first");
    auto *page=card->findChild<QLabel*>("glossary_page_info");
    if (!table||!add||!remove||!save||!reload||!next||!first||!page ||
        table->rowCount()!=100||!add->isEnabled()||save->isEnabled()||
        !page->text().contains("Всего: 105")) return 100;
    auto *search=card->findChild<QLineEdit*>("glossary_search");
    auto *filter=card->findChild<QComboBox*>("glossary_filter");
    auto *clear=card->findChild<QPushButton*>("glossary_clear_filters");
    if (!search || !filter || !clear) return 101;
    search->setText("词104");
    if (table->rowCount()!=1 || table->item(0,0)->text()!="词104" || next->isEnabled() ||
        !page->text().contains("найдено: 1") || save->isEnabled()) return 101;
    if (!edit(table,0,1,"Исправленный термин")) return 101;
    search->setText("ИСПРАВЛЕННЫЙ");
    if (table->rowCount()!=1 || table->item(0,0)->text()!="词104" || !save->isEnabled()) return 101;
    search->setText("NO_SUCH_SYNTHETIC_TERM");
    if (table->rowCount()!=0 || next->isEnabled()) return 101;
    clear->click();
    filter->setCurrentIndex(1);
    if (table->rowCount()!=0) return 101;
    filter->setCurrentIndex(2);
    if (table->rowCount()!=0) return 101;
    clear->click();
    QTest::mouseClick(next,Qt::LeftButton);
    if (table->rowCount()!=5 || table->item(4,0)->text()!="词104" ||
        table->item(4,1)->text()!="Исправленный термин") return 101;
    table->selectRow(3);
    if (table->item(3,0)->text()!="词103"||!remove->isEnabled()) return 102;
    QTest::mouseClick(remove,Qt::LeftButton);
    if (table->rowCount()!=4||!save->isEnabled()) return 103;
    QTest::mouseClick(add,Qt::LeftButton);
    if (table->rowCount()!=5 || !edit(table,4,0,"新词") ||
        !edit(table,4,1,"Новый термин") || !edit(table,4,2,"Контекст")) return 104;
    QTest::mouseClick(first,Qt::LeftButton);
    if (table->rowCount()!=100||!save->isEnabled()) return 105;
    // The dirty patch survives page switching and persists by original row IDs.
    QTest::mouseClick(save,Qt::LeftButton);
    if (!waitFor([&]{return card->loaded()&&card->sourceLoaded()&&add->isEnabled()&&!save->isEnabled();}))
        return 106;
    QTest::mouseClick(next,Qt::LeftButton);
    if (table->rowCount()!=5) return 107;
    bool edited=false,added=false,removed=true;
    for (int row=0;row<table->rowCount();++row) {
        const auto original=table->item(row,0)->text();
        if (original=="词104") edited=table->item(row,1)->text()=="Исправленный термин";
        if (original=="新词") added=table->item(row,1)->text()=="Новый термин"&&table->item(row,2)->text()=="Контекст";
        if (original=="词103") removed=false;
    }
    // 新词 sorts before 词000, so it may be on the first page.
    if (!added) {
        QTest::mouseClick(first,Qt::LeftButton);
        for (int row=0;row<table->rowCount();++row)
            if (table->item(row,0)->text()=="新词")
                added=table->item(row,1)->text()=="Новый термин"&&table->item(row,2)->text()=="Контекст";
    }
    if (!edited||!added||!removed||!card->grab().save(QDir(output).filePath("glossary_saved.png"))) return 108;
    QTest::mouseClick(reload,Qt::LeftButton);
    if (!waitFor([&]{return card->loaded()&&card->sourceLoaded()&&add->isEnabled()&&!save->isEnabled();})) return 109;
    return 0;
}
