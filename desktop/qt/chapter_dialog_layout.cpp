#include "chapter_dialog.h"
#include <QDialogButtonBox>
#include <QHBoxLayout>
#include <QTextDocument>
#include <QUrl>
#include <QVBoxLayout>

namespace {
class OfflineBrowser final : public QTextBrowser {
public:
    using QTextBrowser::QTextBrowser;
protected:
    QVariant loadResource(int, const QUrl &) override { return {}; }
};
QLabel *label(const QString &id = {}) {
    auto *w = new QLabel;
    w->setTextFormat(Qt::PlainText);
    w->setTextInteractionFlags(Qt::TextSelectableByMouse);
    w->setWordWrap(true);
    if (!id.isEmpty()) w->setObjectName(id);
    return w;
}
QPushButton *button(QLayout *layout,const QString &title,const QString &id) {
    auto *w = new QPushButton(title);
    w->setObjectName(id);
    layout->addWidget(w);
    return w;
}
}

void ChapterDialog::buildRulate() {
    setObjectName("card_rulate_viewer");
    resize(900,670);
    auto *layout = new QVBoxLayout(this);
    title_ = label("chapter_view_title");
    layout->addWidget(title_);
    meta_ = label("chapter_view_meta");
    layout->addWidget(meta_);
    browser_ = new OfflineBrowser;
    browser_->setObjectName("chapter_rulate_text");
    browser_->setOpenLinks(false);
    browser_->setOpenExternalLinks(false);
    layout->addWidget(browser_,1);
    auto *buttons = new QDialogButtonBox(QDialogButtonBox::Close);
    connect(buttons,&QDialogButtonBox::rejected,this,&ChapterDialog::reject);
    layout->addWidget(buttons);
}

void ChapterDialog::buildSource() {
    setObjectName("card_source_editor");
    resize(1050,760);
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(10,10,10,10);
    root->setSpacing(8);
    auto *top = new QHBoxLayout;
    prev_ = button(top,"←","chapter_source_prev");
    next_ = button(top,"→","chapter_source_next");
    prev_->setFixedWidth(42);
    next_->setFixedWidth(42);
    title_ = label("chapter_view_title");
    auto font = title_->font();
    font.setBold(true);
    font.setPointSize(font.pointSize()+1);
    title_->setFont(font);
    top->addWidget(title_,1);
    root->addLayout(top);
    auto *meta = new QHBoxLayout;
    meta_ = label("chapter_view_meta");
    meta->addWidget(meta_,1);
    recollect_ = button(meta,"↻ Пересобрать главу…","chapter_recollect");
    recollect_->setEnabled(false);
    recollect_->setToolTip("Повторное чтение сохранённого HTTPS-адреса с предпросмотром. Браузерные источники пока не поддерживаются.");
    connect(recollect_,&QPushButton::clicked,this,&ChapterDialog::recollect);
    root->addLayout(meta);
    editor_ = new QPlainTextEdit;
    editor_->setObjectName("chapter_source_text");
    editor_->setLineWrapMode(QPlainTextEdit::WidgetWidth);
    editor_->setReadOnly(true);
    root->addWidget(editor_,1);
    status_ = label("chapter_source_status");
    root->addWidget(status_);
    auto *actions = new QHBoxLayout;
    save_ = button(actions,"Сохранить копию","chapter_source_save");
    export_ = button(actions,"Экспорт TXT","chapter_source_export");
    reset_ = button(actions,"Вернуть оригинал","chapter_source_reset");
    actions->addStretch();
    close_ = button(actions,"Закрыть","chapter_source_close");
    root->addLayout(actions);
    connect(prev_,&QPushButton::clicked,this,[this]{navigate(-1);});
    connect(next_,&QPushButton::clicked,this,[this]{navigate(1);});
    connect(save_,&QPushButton::clicked,this,[this]{saveCopy();});
    connect(export_,&QPushButton::clicked,this,&ChapterDialog::exportText);
    connect(reset_,&QPushButton::clicked,this,[this]{
        if (!ready_ || !writable_ || saving_) return;
        editor_->setPlainText(row_["source_text"].toString());
        editor_->document()->setModified(true);
        updateControls();
    });
    connect(close_,&QPushButton::clicked,this,&ChapterDialog::accept);
    connect(editor_,&QPlainTextEdit::textChanged,this,&ChapterDialog::updateControls);
    connect(editor_->document(),&QTextDocument::modificationChanged,this,&ChapterDialog::updateControls);
}
