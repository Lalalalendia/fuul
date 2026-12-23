#include "project_card.h"
#include "window.h"
#include <QApplication>
#include <QDir>
#include <QElapsedTimer>
#include <QTest>
#include <QTabBar>
#include <QHeaderView>
#include <QPushButton>
#include <QLineEdit>
#include <QListView>
#include <QProgressBar>
#include <QListWidget>
#include <QPlainTextEdit>
#include <QTextBrowser>
#include <QTextEdit>
#include <QTextDocument>
#include "chapter_dialog.h"
#include <functional>

bool runAdSettingsScopeTest();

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
bool shot(QWidget *card, const QString &out, const QString &name) {
    QTest::qWait(100);
    return card->grab().save(QDir(out).filePath(name + ".png"));
}

int projectControls(Window &window,ProjectCard *card,QTabWidget *workspace,
                    QTableWidget *rulate,QTableWidget *toc,const QString &out,bool write) {
    auto *life=card->findChild<QComboBox*>("card_lifecycle");
    auto *link=card->findChild<QPushButton*>("card_link_chapters");
    auto *unlink=card->findChild<QPushButton*>("card_unlink_chapters");
    if (!life || !link || !unlink || life->isEnabled()!=write || life->currentIndex()!=0) return 101;
    if (!write) return !link->isEnabled() && !unlink->isEnabled()?0:102;
    life->showPopup();
    auto *view=life->view();
    const auto target=view->model()->index(1,0);
    QTest::mouseClick(view->viewport(),Qt::LeftButton,Qt::NoModifier,view->visualRect(target).center());
    if (!waitFor([&]{return card->loaded() && card->sourceLoaded() && window.loaded() &&
        life->isEnabled() && life->currentIndex()==1;})) return 103;
    workspace->setCurrentIndex(1);
    if (!click(toc,0,1)) return 104;
    toc->selectionModel()->select(toc->model()->index(1,0),QItemSelectionModel::Select|QItemSelectionModel::Rows);
    workspace->setCurrentIndex(0);
    if (!click(rulate,0,1)) return 105;
    rulate->selectionModel()->select(rulate->model()->index(1,0),QItemSelectionModel::Select|QItemSelectionModel::Rows);
    if (!link->isEnabled()) return 106;
    QTest::mouseClick(link,Qt::LeftButton);
    if (!waitFor([&]{return card->loaded() && card->sourceLoaded() && rulate->item(1,4) &&
        rulate->item(1,4)->text()=="#2, #4";})) return 107;
    if (!click(rulate,0,1) || !unlink->isEnabled()) return 108;
    QTest::mouseClick(unlink,Qt::LeftButton);
    if (!waitFor([&]{return card->loaded() && card->sourceLoaded() && rulate->item(0,4) &&
        rulate->item(0,4)->text()=="—" && rulate->item(1,4)->text()=="#2, #4";}) ||
        !shot(card,out,"card_local_controls_saved")) return 109;
    return 0;
}

int chapterViews(ProjectCard *card,QTabWidget *workspace,QTableWidget *rulate,QTableWidget *toc,
                 const QString &out,bool write) {
    if (workspace->currentIndex()!=0 || !click(rulate,0,3)) return 70;
    auto *viewer=card->findChild<QDialog*>("card_rulate_viewer");
    if (!viewer || !viewer->isModal()) return 71;
    auto *browser=viewer->findChild<QTextBrowser*>("chapter_rulate_text");
    if (!browser || !waitFor([&]{return browser->toPlainText().contains("synthetic-rulate-body");}) ||
        browser->openLinks() || browser->openExternalLinks() || !shot(viewer,out,"chapter_rulate_viewer")) return 72;
    viewer->reject();
    if (!waitFor([&]{return !card->findChild<QDialog*>("card_rulate_viewer");})) return 73;
    workspace->setCurrentIndex(1);
    if (!click(toc,0,1) || !click(toc,0,1,true)) return 74;
    auto *editor=card->findChild<QDialog*>("card_source_editor");
    if (!editor || !editor->isModal()) return 75;
    auto *text=editor->findChild<QPlainTextEdit*>("chapter_source_text");
    auto *save=editor->findChild<QPushButton*>("chapter_source_save");
    auto *next=editor->findChild<QPushButton*>("chapter_source_next");
    auto *prev=editor->findChild<QPushButton*>("chapter_source_prev");
    auto *recollect=editor->findChild<QPushButton*>("chapter_recollect");
    if (!recollect || recollect->isEnabled() || !recollect->toolTip().contains("HTTPS")) return 76;
    auto *meta=editor->findChild<QLabel*>("chapter_view_meta");
    auto *status=editor->findChild<QLabel*>("chapter_source_status");
    if (!text || !save || !next || !prev || !meta || !status ||
        !waitFor([&]{return next->isEnabled() && text->toPlainText()=="synthetic-source-body 甲乙丙";}) ||
        text->isReadOnly()==write || save->isEnabled()!=write || prev->isEnabled() ||
        !shot(editor,out,"chapter_source_editor")) return 76;
    QTest::mouseClick(next,Qt::LeftButton);
    if (!waitFor([&]{return prev->isEnabled() && meta->text().contains("Глава #4 |");})) return 77;
    QTest::mouseClick(prev,Qt::LeftButton);
    if (!waitFor([&]{return next->isEnabled() && meta->text().contains("Глава #2 |");})) return 78;
    if (write) {
        text->setPlainText("手动修订 — сохранённая копия");
        text->document()->setModified(true);
        QTest::mouseClick(save,Qt::LeftButton);
        if (!waitFor([&]{return save->isEnabled() && status->text().contains("ручная копия сохранена") &&
            text->toPlainText()=="手动修订 — сохранённая копия";}) ||
            !shot(editor,out,"chapter_source_saved")) return 79;
    }
    editor->accept();
    if (!waitFor([&]{return !card->findChild<QDialog*>("card_source_editor") &&
        card->loaded() && card->sourceLoaded();})) return 80;
    if (write && (toc->item(0,2)->text()!="Отредактирована" || toc->item(0,4)->text()!="Устарела")) return 81;
    workspace->setCurrentIndex(0);
    return 0;
}

int translationViews(ProjectCard *card,QTabWidget *workspace,QTableWidget *toc,const QString &out,bool write) {
    workspace->setCurrentIndex(1);
    if (!click(toc,0,4)) return 83;
    auto *dialog=card->findChild<QDialog*>("card_translation_editor");
    if (!dialog || !dialog->isModal()) return 84;
    auto *chapters=dialog->findChild<QTableWidget*>("translation_chapters");
    auto *tabs=dialog->findChild<QTabWidget*>("translation_views");
    auto *preview=dialog->findChild<QTextEdit*>("translation_preview");
    auto *rich=dialog->findChild<QTextEdit*>("translation_rich");
    auto *code=dialog->findChild<QPlainTextEdit*>("translation_code");
    auto *save=dialog->findChild<QPushButton*>("translation_save");
    auto *status=dialog->findChild<QLabel*>("translation_status");
    if (!chapters || !tabs || !preview || !rich || !code || !save || !status ||
        chapters->rowCount()!=3 || tabs->count()!=4 ||
        !waitFor([&]{return preview->toPlainText()=="Короткий перевод с остатком 甲.";}) ||
        !preview->isReadOnly() || save->isEnabled() ||
        !shot(dialog,out,"chapter_translation_editor")) return 85;
    tabs->setCurrentIndex(2);
    const auto original=QString("<p>Короткий перевод с остатком 甲.</p>");
    if (code->toPlainText()!=original || code->isReadOnly()==write ||
        !preview->toPlainText().isEmpty()) return 86;
    tabs->setCurrentIndex(1);
    if (rich->toPlainText()!="Короткий перевод с остатком 甲." || rich->isReadOnly()==write ||
        !code->toPlainText().isEmpty()) return 87;
    tabs->setCurrentIndex(2);
    if (code->toPlainText()!=original || save->isEnabled()) return 88;
    auto *alice=dialog->findChild<QPushButton*>("translation_alice_selection");
    // An isolated fixture must never be permitted to send to Alice.
    if (!alice || alice->isEnabled() || !alice->toolTip().contains(":8765")) return 88;
    auto *bookQc=dialog->findChild<QPushButton*>("translation_book_qc");
    auto *bookStop=dialog->findChild<QPushButton*>("translation_book_qc_stop");
    auto *bookSummary=dialog->findChild<QLabel*>("translation_book_qc_summary");
    auto *bookFindings=dialog->findChild<QListWidget*>("translation_book_findings");
    if (!bookQc||!bookStop||!bookSummary||!bookFindings||!bookQc->isEnabled()) return 88;
    bookQc->click();
    if (!waitFor([&]{return bookQc->isEnabled() && bookSummary->text().contains("проверено 3 из 4");})||
        bookStop->isEnabled()||bookFindings->count()==0) return 88;
    auto *toggle=dialog->findChild<QPushButton*>("translation_literal_toggle");
    auto *find=dialog->findChild<QLineEdit*>("translation_literal_find");
    auto *replacement=dialog->findChild<QLineEdit*>("translation_literal_replace");
    auto *nextMatch=dialog->findChild<QPushButton*>("translation_literal_next");
    auto *replaceOne=dialog->findChild<QPushButton*>("translation_literal_one");
    auto *replaceAll=dialog->findChild<QPushButton*>("translation_literal_all");
    if (!toggle||!find||!replacement||!nextMatch||!replaceOne||!replaceAll) return 88;
    toggle->click();
    find->setText("остатком");
    nextMatch->click();
    if ((write?rich:preview)->textCursor().selectedText()!="остатком"||
        replaceOne->isEnabled()!=write||replaceAll->isEnabled()!=write||save->isEnabled()) return 88;
    if (write) {
        replacement->setText("остатком");
        replaceAll->click();
        if (save->isEnabled()) return 88;
        replacement->setText("текстом");
        replaceOne->click();
        if (!rich->toPlainText().contains("с текстом 甲.")||!save->isEnabled()) return 88;
    }
    toggle->click();
    tabs->setCurrentIndex(2);
    if (write) {
        const auto html=QString("<h2>Глава 2</h2><p>Исправленный перевод.</p><p><b>Сохранённый формат.</b></p>");
        code->setPlainText(html);
        if (!save->isEnabled()) return 89;
        tabs->setCurrentIndex(0);
        if (!preview->toPlainText().contains("Исправленный перевод.")) return 90;
        tabs->setCurrentIndex(1);
        if (!rich->toPlainText().contains("Сохранённый формат.")) return 91;
        tabs->setCurrentIndex(2);
        if (code->toPlainText()!=html) return 92;
        QTest::mouseClick(save,Qt::LeftButton);
        if (!waitFor([&]{return chapters->item(0,3)->text()=="Отредактирована" &&
            code->toPlainText()==html && status->text().contains("Сохранённый снимок");}) ||
            save->isEnabled() || !shot(dialog,out,"chapter_translation_saved")) return 93;
    }
    if (!click(chapters,1) || !waitFor([&]{return code->toPlainText()==original &&
        status->text().contains("Глава #4 | Сохранённый снимок");})) return 94;
    if (!click(chapters,0) || !waitFor([&]{return status->text().contains("Глава #2 | Сохранённый снимок");})) return 95;
    if (write && !code->toPlainText().contains("Исправленный перевод.")) return 96;
    dialog->reject();
    if (!waitFor([&]{return !card->findChild<QDialog*>("card_translation_editor") &&
        card->loaded() && card->sourceLoaded();})) return 97;
    if (write && toc->item(0,4)->text()!="Отредактирована") return 98;
    workspace->setCurrentIndex(0);
    return 0;
}

int qualityAndLogs(ProjectCard *card,QTabWidget *tabs,const QString &output) {
    const auto visit = [tabs](int index) {
        QTest::mouseClick(tabs->tabBar(),Qt::LeftButton,Qt::NoModifier,tabs->tabBar()->tabRect(index).center());
        return tabs->currentIndex() == index;
    };
    if (!visit(5)) return 57;
    auto *terms = card->findChild<QTableWidget*>("card_consistency_terms");
    auto *evidence = card->findChild<QTableWidget*>("card_consistency_evidence");
    auto *termSummary = card->findChild<QLabel*>("card_consistency_summary");
    if (!terms || !evidence || !termSummary || terms->columnCount()!=8 || evidence->columnCount()!=6 ||
        !termSummary->text().contains("переведённых глав: 4") ||
        !termSummary->text().contains("Нет глав с alignment provenance.") ||
        !shot(card,output,"card_07_tab_5")) return 58;
    auto *termStart=card->findChild<QPushButton*>("card_consistency_start");
    auto *termStop=card->findChild<QPushButton*>("card_consistency_stop");
    auto *termStatus=card->findChild<QLabel*>("card_consistency_status");
    auto *termIssues=card->findChild<QCheckBox*>("card_consistency_issues");
    auto *termSearch=card->findChild<QLineEdit*>("card_consistency_search");
    if (!termStart || !termStop || !termStatus || !termIssues || !termSearch || !termStart->isEnabled()) return 58;
    const auto *glossaryWarning=card->findChild<QLabel*>("card_glossary_warning");
    if (!glossaryWarning) return 58;
    const bool conflict=glossaryWarning->toolTip().contains("JSON и SQLite различаются");
    QTest::mouseClick(termStart,Qt::LeftButton);
    if (!waitFor([&]{return termStart->isEnabled() &&
        termStatus->text()==(conflict?"Конфликт глоссария":"Нет проверенных глав");}) ||
        termStop->isEnabled() || terms->rowCount()!=0 || evidence->rowCount()!=0) {
        qWarning("Consistency fixture: conflict=%d status=%s summary=%s",int(conflict),
            qPrintable(termStatus->text()),qPrintable(termSummary->text()));
        return 58;
    }
    if (conflict) {
        if (!termSummary->text().contains("JSON и SQLite различаются") ||
            !shot(card,output,"card_07_consistency_conflict")) return 58;
        termIssues->setChecked(false);
        if (terms->rowCount()!=0) return 58;
    } else {
        // No verified revisions: zero coverage must never be shown as a clean book.
        if (!termSummary->text().contains("Проверено 0 из 4")) return 58;
        termIssues->setChecked(false);
        if (terms->rowCount()==0 || terms->item(0,0)->text()!="Нет данных") return 58;
        termSearch->setText("NO_SUCH_SYNTHETIC_TERM");
        if (terms->rowCount()!=0 || evidence->rowCount()!=0) return 58;
        termSearch->clear();
        if (!shot(card,output,"card_07_consistency_unverified")) return 58;
    }
    if (!visit(6)) return 59;
    auto *quick = card->findChild<QPushButton*>("card_review_quick");
    auto *stop = card->findChild<QPushButton*>("card_review_stop");
    auto *summary = card->findChild<QLabel*>("card_review_summary");
    auto *findings = card->findChild<QTableWidget*>("card_review_findings");
    auto *detail = card->findChild<QPlainTextEdit*>("card_review_details");
    if (!quick || !stop || !summary || !findings || !detail || !quick->isEnabled() ||
        findings->columnCount()!=7 || !shot(card,output,"card_08_tab_6")) return 60;
    QTest::mouseClick(quick,Qt::LeftButton);
    if (!waitFor([&]{return quick->isEnabled() && summary->text().contains("проверено 3 из 4");}) ||
        stop->isEnabled() || findings->rowCount()==0) return 61;
    if (!click(findings,0) || !detail->toPlainText().contains("DETAILS:") ||
        !shot(card,output,"card_08_review_results")) return 62;
    auto *open=card->findChild<QPushButton*>("card_review_open_chapter");
    auto *evidenceOpen=card->findChild<QPushButton*>("card_consistency_open_chapter");
    if (!open || !evidenceOpen || evidenceOpen->isEnabled()) return 62;
    int target=-1;
    for (int i=0;i<findings->rowCount();++i)
        if (findings->item(i,0)->data(Qt::UserRole+1).toLongLong()==7) {target=i;break;}
    if (target<0 || !click(findings,target) || !open->isEnabled()) return 62;
    open->click();
    QDialog *editor=nullptr;
    if (!waitFor([&]{
        editor=card->findChild<QDialog*>("card_translation_editor");
        if (!editor) return false;
        const auto *chapters=editor->findChild<QTableWidget*>("translation_chapters");
        const auto *preview=editor->findChild<QTextEdit*>("translation_preview");
        return chapters && preview && chapters->currentRow()>=0 &&
            chapters->item(chapters->currentRow(),0)->text()=="7" && !preview->toPlainText().isEmpty();
    })) return 62;
    editor->reject();
    if (!waitFor([&]{return !card->findChild<QDialog*>("card_translation_editor");}) ||
        !visit(7)) return 63;
    auto *events = card->findChild<QListWidget*>("card_log_events");
    auto *filter = card->findChild<QComboBox*>("card_log_filter");
    auto *search = card->findChild<QLineEdit*>("card_log_search");
    auto *raw = card->findChild<QPlainTextEdit*>("card_log_raw");
    auto *logTabs = card->findChild<QTabWidget*>("card_log_tabs");
    auto *clear = card->findChild<QPushButton*>("card_log_clear");
    if (!events || !filter || !search || !raw || !logTabs || !clear || events->count()<3 ||
        !shot(card,output,"card_09_tab_7")) return 64;
    filter->setCurrentText("Качество");
    search->setText("завершена");
    if (events->count()!=1 || !events->item(0)->text().contains("Быстрая проверка завершена")) return 65;
    events->setCurrentRow(0);
    if (!card->findChild<QPlainTextEdit*>("card_log_details")->toPlainText().contains("QC-кэш не изменён")) return 66;
    logTabs->setCurrentIndex(1);
    if (!raw->toPlainText().contains("Оглавление прочитано") ||
        !raw->toPlainText().contains("Быстрая проверка завершена") ||
        !shot(card,output,"card_09_technical_log")) return 67;
    QTest::mouseClick(clear,Qt::LeftButton);
    if (events->count()!=0 || !raw->toPlainText().isEmpty()) return 68;
    return 0;
}
}

int runCardTest(Window &window, const QString &output, bool write, bool translationWrite, bool glossaryWrite) {
    if (!runAdSettingsScopeTest() || !QDir().mkpath(output)) return 30;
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
    if (!card->isModal() || window.fixtureWritable()!=(write||translationWrite||glossaryWrite)) return 35;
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
    // Connected actions must be present and correctly gated in read-only fixtures.
    for (const auto &name:QStringList{"card_open_rulate","card_add_source","card_load_translation",
                                      "card_manual_text","card_api_keys","card_publish",
                                      "card_export_rulate_book","card_collect_source_toc","card_delete_project",
                                      "card_discover_source"}) {
        auto *action=card->findChild<QPushButton*>(name);
        if (!action || action->toolTip().contains("ещё не подключено") ||
            (!window.fixtureWritable() && action->isEnabled())) return 39;
    }
    if (!shot(card, output, "card_00_project_rulate")) return 38;
    if (glossaryWrite) {
        const auto code=runGlossaryCardActions(card,cardTabs,output);
        if (code!=0) return code;
        card->reject();
        return waitFor([&]{return !window.findChild<QDialog*>("project_card");})?0:99;
    }
    if (!translationWrite) {
        if (const auto code=chapterViews(card,workspace,rulate,toc,output,write);code!=0) return code;
    }
    if (!write) {
        if (const auto code=translationViews(card,workspace,toc,output,translationWrite);code!=0) return code;
    }
    if (!translationWrite) {
        if (const auto code=projectControls(window,card,workspace,rulate,toc,output,write);code!=0) return code;
    }
    if (write||translationWrite) {
        card->reject();
        return waitFor([&]{return !window.findChild<QDialog*>("project_card");})?0:82;
    }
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
    QTest::mouseClick(cardTabs->tabBar(), Qt::LeftButton, Qt::NoModifier, cardTabs->tabBar()->tabRect(1).center());
    auto *ads = card->findChild<QTableView*>("card_ad_projects");
    auto *adTitle = card->findChild<QLineEdit*>("card_ad_title");
    auto *adUsage = card->findChild<QLabel*>("card_ad_usage");
    if (!ads || !adTitle || !adUsage ||
        !waitFor([&] { return ads->model()->rowCount() == 1 && adTitle->text() == "Короткий эталон"; }) ||
        !adTitle->isReadOnly() || ads->model()->index(0,1).data().toString() != "900002" ||
        ads->model()->index(0,2).data().toString() != "2" ||
        ads->model()->index(0,3).data().toString() != "1") return 50;
    auto *adBook=card->findChild<QPushButton*>("card_ad_edit_book");
    auto *adPool=card->findChild<QPushButton*>("card_ad_edit_pool");
    auto *adMaintain=card->findChild<QPushButton*>("card_ad_maintain");
    auto *adRefresh=card->findChild<QPushButton*>("card_ad_refresh");
    if (!adBook || !adPool || !adMaintain || !adRefresh ||
        adBook->isEnabled() || adPool->isEnabled() || adMaintain->isEnabled() || !adRefresh->isEnabled() ||
        adBook->toolTip().contains("не подключено") || adMaintain->toolTip().contains("не подключено"))
        return 51;
    adRefresh->click();
    if (!waitFor([&]{return adRefresh->isEnabled() && adTitle->text()=="Короткий эталон";}) ||
        !shot(card, output, "card_03_tab_1")) return 51;
    QTest::mouseClick(cardTabs->tabBar(), Qt::LeftButton, Qt::NoModifier, cardTabs->tabBar()->tabRect(2).center());
    auto *daily = card->findChild<QTableView*>("card_statistics_daily");
    auto *bookmarks = card->findChild<QTableView*>("card_statistics_bookmarks");
    auto *income = card->findChild<QLabel*>("card_stat_income_all");
    auto *tokens = card->findChild<QLabel*>("card_stat_api_total_tokens");
    auto *total = card->findChild<QLabel*>("card_stat_bookmarks_total");
    auto *details = card->findChild<QTabWidget*>("card_statistics_tabs");
    auto *refresh = card->findChild<QPushButton*>("card_statistics_refresh");
    if (!daily || !bookmarks || !income || !tokens || !total || !details || !refresh ||
        daily->model()->rowCount() != 4 || income->text() != "331.00" ||
        tokens->text() != "3.5k" || total->text() != "17" ||
        bookmarks->model()->index(0,2).data().toString() != "17") return 52;
    if (!shot(card, output, "card_04_tab_2")) return 53;
    QTest::mouseClick(details->tabBar(), Qt::LeftButton, Qt::NoModifier, details->tabBar()->tabRect(1).center());
    if (details->currentIndex() != 1 || !shot(card, output, "card_04_statistics_bookmarks")) return 54;
    QTest::mouseClick(refresh, Qt::LeftButton);
    if (!waitFor([&] { return refresh->isEnabled(); }) || income->text() != "331.00") return 55;
    QTest::mouseClick(cardTabs->tabBar(), Qt::LeftButton, Qt::NoModifier, cardTabs->tabBar()->tabRect(3).center());
    auto *tasks = card->findChild<QListView*>("card_tasks_list");
    auto *tasksStatus = card->findChild<QLabel*>("card_tasks_status");
    auto *network=card->findChild<QLabel*>("card_tasks_network");
    auto *taskProgress=card->findChild<QProgressBar*>("card_tasks_progress");
    auto *taskFilter=card->findChild<QComboBox*>("card_tasks_filter");
    if (!tasks || !tasksStatus || !network || !taskProgress || !taskFilter || tasks->model()->rowCount()!=0 ||
        !tasksStatus->text().contains("Нет заданий") || !network->text().contains("проверялась") ||
        !taskProgress->isHidden() || taskFilter->isEnabled() ||
        !shot(card, output, "card_05_tab_3")) return 56;
    if (const auto code = qualityAndLogs(card,cardTabs,output); code != 0) return code;
    card->reject();
    if (!waitFor([&] { return window.findChild<QDialog*>("project_card") == nullptr; })) return 43;
    return 0;
}
