#include "translation_dialog.h"
#include <QAbstractItemView>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QSplitter>
#include <QVBoxLayout>
#include <QTextDocument>
#include <QTextCharFormat>
#include <QTextCursor>
#include <QFont>
#include <QColor>
#include <QStringList>
#include <QUrl>

namespace {
class OfflineEdit final : public QTextEdit {
public:
    using QTextEdit::QTextEdit;
protected:
    QVariant loadResource(int,const QUrl &) override { return {}; }
};
QVBoxLayout *column(QWidget *w,int margin=0,int spacing=6) {
    auto *layout=new QVBoxLayout(w);
    layout->setContentsMargins(margin,margin,margin,margin);
    layout->setSpacing(spacing);
    return layout;
}
QLabel *label(const QString &text,const QString &id={}) {
    auto *w=new QLabel(text);
    w->setTextFormat(Qt::PlainText);
    w->setTextInteractionFlags(Qt::TextSelectableByMouse);
    w->setWordWrap(true);
    if (!id.isEmpty()) w->setObjectName(id);
    return w;
}
QPushButton *button(QLayout *layout,const QString &title,const QString &id={}) {
    auto *b=new QPushButton(title);
    if (!id.isEmpty()) b->setObjectName(id);
    layout->addWidget(b);
    return b;
}
void pending(QLayout *layout,const QString &title) {
    auto *b=button(layout,title);
    b->setEnabled(false);
    b->setToolTip("Действие ещё не подключено");
}
QString state(const QJsonObject &r) {
    if (r["translated_text_len"].toInteger()<=0) return "Нет перевода";
    const auto v=r["translation_status"].toString();
    return v=="edited"?"Отредактирована":v=="stale"?"Устарела":v=="failed"?"Ошибка":"Переведена";
}
}

void TranslationDialog::build() {
    setObjectName("card_translation_editor");
    resize(1400,800);
    auto *root=column(this,8,8);
    auto *split=new QSplitter(Qt::Horizontal);
    root->addWidget(split,1);
    split->addWidget(buildToc(chapters_));
    split->addWidget(buildEditor());
    split->addWidget(buildQc());
    split->setStretchFactor(0,27);
    split->setStretchFactor(1,53);
    split->setStretchFactor(2,20);
    split->setSizes({360,760,300});
}
QWidget *TranslationDialog::buildToc(const QJsonArray &chapters) {
    toc_=new QTableWidget(0,5);
    toc_->setObjectName("translation_chapters");
    toc_->setHorizontalHeaderLabels({"№","Название","Тип","","QC"});
    toc_->verticalHeader()->hide();
    toc_->setSelectionBehavior(QAbstractItemView::SelectRows);
    toc_->setSelectionMode(QAbstractItemView::SingleSelection);
    toc_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    auto *header=toc_->horizontalHeader();
    for (int col=0;col<5;++col)
        header->setSectionResizeMode(col,col==1?QHeaderView::Stretch:QHeaderView::ResizeToContents);
    for (const auto &entry:chapters) {
        const auto row=entry.toObject();
        const int index=toc_->rowCount();
        toc_->insertRow(index);
        const auto s=state(row);
        const QStringList values{QString::number(row["chapter_index"].toInteger()),
            row["chapter_title"].toString(),"—",s,"—"};
        for (int col=0;col<5;++col) toc_->setItem(index,col,new QTableWidgetItem(values[col]));
        toc_->item(index,3)->setForeground(QColor(s=="Устарела"?"#b27600":s=="Нет перевода"||s=="Ошибка"?"#c23b3b":"#218c4f"));
    }
    connect(toc_,&QTableWidget::currentCellChanged,this,[this](int row,int,int,int){select(row);});
    return toc_;
}
QWidget *TranslationDialog::buildEditor() {
    auto *page=new QWidget;
    auto *root=column(page);
    auto *actions=new QHBoxLayout;
    save_=button(actions,"💾 Сохранить в БД","translation_save");
    txt_=button(actions,"📄 TXT","translation_txt");
    htmlExport_=button(actions,"🌐 HTML","translation_html_export");
    reload_=button(actions,"↻ Вернуть сохранённый","translation_reload");
    pending(actions,"🗑 Удалить главу");
    alice_=button(actions,"Alice: выделение…","translation_alice_selection");
    alice_->setEnabled(false);
    alice_->setToolTip("Сохранённая глава; выделите уникальный фрагмент внутри одного абзаца. Требуется локальный сервер Alice :8765.");
    connect(alice_,&QPushButton::clicked,this,&TranslationDialog::aliceSelection);
    actions->addStretch();
    root->addLayout(actions);
    auto *maintenance=new QHBoxLayout;
    rulate_=label("Rulate: —");
    maintenance->addWidget(rulate_,1);
    pending(maintenance,"♻");
    pending(maintenance,"🗑");
    pending(maintenance,"⏹ Стоп");
    root->addLayout(maintenance);
    title_=new QLineEdit;
    title_->setObjectName("translation_title");
    title_->setReadOnly(true);
    root->addWidget(title_);
    auto *finder=new QHBoxLayout;
    latin_=new QCheckBox("Латиница");
    cjk_=new QCheckBox("CJK");
    latin_->setChecked(true);cjk_->setChecked(true);
    finder->addWidget(latin_);finder->addWidget(cjk_);
    auto *find=button(finder,"🔎 Найти","translation_find");
    auto *prev=button(finder,"◀");
    auto *next=button(finder,"▶");
    toggleFind_=button(finder,"Поиск/замена","translation_literal_toggle");
    findStatus_=label("");
    finder->addWidget(findStatus_,1);
    root->addLayout(finder);
    findPanel_=new QWidget;
    auto *findLayout=column(findPanel_,0,4);
    auto *searchRow=new QHBoxLayout;
    findText_=new QLineEdit;
    findText_->setObjectName("translation_literal_find");
    findText_->setPlaceholderText("Текст в текущей главе");
    findText_->setMaxLength(4096);
    searchRow->addWidget(findText_,1);
    matchCase_=new QCheckBox("Регистр");
    matchCase_->setObjectName("translation_literal_case");
    wholeWords_=new QCheckBox("Целые слова");
    wholeWords_->setObjectName("translation_literal_words");
    searchRow->addWidget(matchCase_);
    searchRow->addWidget(wholeWords_);
    findPrev_=button(searchRow,"Назад","translation_literal_prev");
    findNext_=button(searchRow,"Далее","translation_literal_next");
    findLayout->addLayout(searchRow);
    auto *replaceRow=new QHBoxLayout;
    replaceText_=new QLineEdit;
    replaceText_->setObjectName("translation_literal_replace");
    replaceText_->setPlaceholderText("Заменить на (пусто — удалить)");
    replaceText_->setMaxLength(4096);
    replaceRow->addWidget(replaceText_,1);
    replaceOne_=button(replaceRow,"Заменить","translation_literal_one");
    replaceAll_=button(replaceRow,"Заменить все","translation_literal_all");
    findLayout->addLayout(replaceRow);
    literalStatus_=label("Только видимый текст текущей главы; изменения сохраняются отдельной кнопкой.","translation_literal_status");
    findLayout->addWidget(literalStatus_);
    findPanel_->hide();
    root->addWidget(findPanel_);
    tabs_=new QTabWidget;
    tabs_->setObjectName("translation_views");
    preview_=new OfflineEdit;
    preview_->setObjectName("translation_preview");
    preview_->setReadOnly(true);
    tabs_->addTab(preview_,"Визуальный просмотр");
    tabs_->addTab(buildRich(),"Редактор");
    code_=new QPlainTextEdit;
    code_->setObjectName("translation_code");
    code_->setFont(QFont("Consolas",10));
    code_->setPlaceholderText("HTML переведённой главы");
    tabs_->addTab(code_,"Код (Источник)");
    alignment_=label("Сопоставление ещё не подключено.");
    tabs_->addTab(alignment_,"Сопоставление");
    root->addWidget(tabs_,1);
    status_=label("Загрузка…","translation_status");
    root->addWidget(status_);
    connect(save_,&QPushButton::clicked,this,&TranslationDialog::save);
    connect(reload_,&QPushButton::clicked,this,[this]{if (discardChanges()) load(row_);});
    connect(txt_,&QPushButton::clicked,this,[this]{exportFile(false);});
    connect(htmlExport_,&QPushButton::clicked,this,[this]{exportFile(true);});
    connect(tabs_,&QTabWidget::currentChanged,this,[this]{materialize();});
    connect(rich_,&QTextEdit::textChanged,this,&TranslationDialog::onRichChanged);
    connect(code_,&QPlainTextEdit::textChanged,this,&TranslationDialog::onCodeChanged);
    connect(find,&QPushButton::clicked,this,[this]{findForeign();});
    connect(next,&QPushButton::clicked,this,[this]{findForeign();});
    connect(prev,&QPushButton::clicked,this,[this]{findForeign(true);});
    connect(toggleFind_,&QPushButton::clicked,this,[this]{
        const bool open=findPanel_->isHidden();
        findPanel_->setVisible(open);
        if (open) {findText_->setFocus();findText_->selectAll();}
    });
    connect(findText_,&QLineEdit::textChanged,this,[this]{updateFindControls();});
    connect(findText_,&QLineEdit::returnPressed,this,[this]{findLiteral();});
    connect(findNext_,&QPushButton::clicked,this,[this]{findLiteral();});
    connect(findPrev_,&QPushButton::clicked,this,[this]{findLiteral(true);});
    connect(replaceOne_,&QPushButton::clicked,this,[this]{replaceLiteral(false);});
    connect(replaceAll_,&QPushButton::clicked,this,[this]{replaceLiteral(true);});
    return page;
}
QWidget *TranslationDialog::buildRich() {
    auto *page=new QWidget;
    auto *layout=column(page,6,6);
    auto *bar=new QHBoxLayout;
    auto *bold=button(bar,"B"),*italic=button(bar,"I"),*underline=button(bar,"U"),*clear=button(bar,"Tx");
    formatting_={bold,italic,underline,clear};
    for (auto *b:formatting_) b->setFixedWidth(36);
    bar->addStretch();
    layout->addLayout(bar);
    rich_=new OfflineEdit;
    rich_->setObjectName("translation_rich");
    rich_->setPlaceholderText("Редактор переведённой главы");
    layout->addWidget(rich_,1);
    connect(bold,&QPushButton::clicked,this,[this]{
        rich_->setFontWeight(rich_->fontWeight()==QFont::Bold?QFont::Normal:QFont::Bold);
    });
    connect(italic,&QPushButton::clicked,this,[this]{rich_->setFontItalic(!rich_->fontItalic());});
    connect(underline,&QPushButton::clicked,this,[this]{rich_->setFontUnderline(!rich_->fontUnderline());});
    connect(clear,&QPushButton::clicked,this,[this]{
        auto cursor=rich_->textCursor();
        if (cursor.hasSelection()) cursor.setCharFormat(QTextCharFormat());
        else rich_->setCurrentCharFormat(QTextCharFormat());
    });
    return page;
}
QWidget *TranslationDialog::buildQc() {
    auto *page=new QWidget;
    auto *root=column(page);
    auto *header=new QHBoxLayout;
    header->addWidget(label("🧪 QC Builder"));
    header->addStretch();
    bookQc_=button(header,"Проверить книгу","translation_book_qc");
    bookQc_->setEnabled(false);
    bookStop_=button(header,"Стоп","translation_book_qc_stop");
    bookStop_->setEnabled(false);
    root->addLayout(header);
    qcSummary_=label("QC: —","translation_qc_summary");
    root->addWidget(qcSummary_);
    root->addWidget(label("⚠ Проблемы текущей главы:"));
    issues_=new QListWidget;
    issues_->setObjectName("translation_qc_issues");
    root->addWidget(issues_,1);
    root->addWidget(label("🌍 Глобальные проблемы книги:"));
    bookSummary_=label("Проверка сохранённых глав не запускалась","translation_book_qc_summary");
    root->addWidget(bookSummary_);
    global_=new QListWidget;
    global_->setObjectName("translation_book_findings");
    global_->setWordWrap(true);
    root->addWidget(global_,1);
    connect(bookQc_,&QPushButton::clicked,this,&TranslationDialog::startBookQc);
    connect(bookStop_,&QPushButton::clicked,this,[this]{stopBookQc("Проверка остановлена");});
    return page;
}
