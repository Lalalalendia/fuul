// Exchange normalized project terms using the existing revision-bound editor.
// Never overwrite an external file or bypass the JSON/SQLite save path.
#include "card_glossary.h"
#include <QComboBox>
#include <QDialog>
#include <QDialogButtonBox>
#include <QDir>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QHash>
#include <QHBoxLayout>
#include <QJsonDocument>
#include <QLineEdit>
#include <QMessageBox>
#include <QRegularExpression>
#include <QSet>
#include <QStringConverter>

namespace {
constexpr qint64 maxFile=4*1024*1024;
constexpr int maxTerms=4096;
constexpr int maxField=32768;
const QStringList fields{"original","rus","note"};

struct Options { QString path; bool merge=false; };

Options choose(QWidget *parent,bool importing) {
    QDialog dialog(parent);
    dialog.setObjectName(importing?"glossary_import_options":"glossary_export_options");
    dialog.setWindowTitle(importing?"Импорт глоссария":"Экспорт терминов");
    dialog.resize(640,180);
    QFormLayout form(&dialog);
    auto *path=new QLineEdit;
    path->setObjectName("glossary_exchange_path");
    auto *browse=new QPushButton("Обзор…");
    auto *row=new QHBoxLayout;
    row->addWidget(path,1);
    row->addWidget(browse);
    form.addRow("Файл JSON / TXT:",row);
    auto *mode=new QComboBox(&dialog);
    mode->setObjectName("glossary_exchange_mode");
    mode->addItems({"Дополнение — только новые термины","Слияние — обновить и добавить"});
    if (importing) form.addRow("Режим:",mode);
    else mode->hide();
    auto *note=new QLabel(importing?
        "Импорт подготавливает изменения. Проверьте их и нажмите «Сохранить в проект». "
        "Существующие дубликаты не объединяются автоматически.":
        "Экспортируются все сохранённые термины (оригинал, перевод, примечание). "
        "Это не резервная копия истории и версий. Существующий файл не заменяется.");
    note->setWordWrap(true);
    form.addRow(note);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->setObjectName("glossary_exchange_buttons");
    buttons->button(QDialogButtonBox::Ok)->setText(importing?"Проверить":"Экспортировать");
    form.addRow(buttons);
    QObject::connect(browse,&QPushButton::clicked,&dialog,[&]{
        const QString filters="JSON (*.json);;Текст (*.txt)";
        const auto file=importing?QFileDialog::getOpenFileName(&dialog,"Глоссарий",QString(),filters)
            :QFileDialog::getSaveFileName(&dialog,"Новый файл терминов","project_glossary.json",filters,
                                          nullptr,QFileDialog::DontConfirmOverwrite);
        if (!file.isEmpty()) path->setText(file);
    });
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted) return {};
    return {path->text().trimmed(),mode->currentIndex()==1};
}

QJsonObject normalized(const QJsonObject &row) {
    const auto original=row["original"].toString().trimmed();
    auto rus=row["rus"];
    if (!rus.isString() && row["translation"].isString()) rus=row["translation"];
    const auto note=row["note"].isUndefined()?QJsonValue(QString()):row["note"];
    if (original.isEmpty() || !rus.isString() || !note.isString()) return {};
    for (const auto &field:{original,rus.toString(),note.toString()})
        if (field.toUtf8().size()>maxField || field.contains(QChar::Null)) return {};
    return {{"original",original},{"rus",rus},{"note",note},
            {"sort_keys",QJsonArray{original.toCaseFolded(),rus.toString().trimmed().toCaseFolded(),
                                    note.toString().trimmed().toCaseFolded()}}};
}

bool append(QJsonArray &rows,const QJsonObject &raw) {
    const auto row=normalized(raw);
    if (row.isEmpty() || rows.size()>=maxTerms) return false;
    rows.append(row);
    return true;
}

bool parseJson(const QByteArray &raw,QJsonArray &rows) {
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(raw,&error);
    if (error.error!=QJsonParseError::NoError) return false;
    if (doc.isArray()) {
        for (const auto &entry:doc.array())
            if (!entry.isObject() || !append(rows,entry.toObject())) return false;
    } else if (doc.isObject()) {
        const auto entries=doc.object();
        for (auto it=entries.constBegin();it!=entries.constEnd();++it) {
            if (!it.value().isObject() && !it.value().isString()) return false;
            auto row=it.value().isObject()?it.value().toObject():QJsonObject{{"rus",it.value()}};
            if (row.contains("original") && row["original"].toString()!=it.key()) return false;
            row["original"]=it.key();
            if (!append(rows,row)) return false;
        }
    } else return false;
    return !rows.isEmpty();
}

bool parseText(const QString &text,QJsonArray &rows) {
    const QRegularExpression separator(QStringLiteral(R"(\t|\s*=>\s*|\s*=\s*)"));
    for (auto line:text.split('\n')) {
        if (line.endsWith('\r')) line.chop(1);
        const auto clean=line.trimmed();
        if (clean.isEmpty() || clean.startsWith('#')) continue;
        // Tabs are the lossless export delimiter, including empty fields.
        // Match the legacy arrows/equality only for non-tab input.
        if (line.contains('\t')) {
            const auto parts=line.split('\t');
            if (parts.size()<2 || parts.size()>3 ||
                !append(rows,{{"original",parts[0].trimmed()},{"rus",parts[1].trimmed()},
                              {"note",parts.value(2).trimmed()}})) return false;
            continue;
        }
        const auto first=separator.match(clean);
        if (!first.hasMatch()) return false;
        const auto second=separator.match(clean,first.capturedEnd());
        const auto original=clean.left(first.capturedStart()).trimmed();
        const auto rus=clean.mid(first.capturedEnd(),second.hasMatch()?
            second.capturedStart()-first.capturedEnd():-1).trimmed();
        const auto note=second.hasMatch()?clean.mid(second.capturedEnd()).trimmed():QString();
        if (!append(rows,{{"original",original},{"rus",rus},{"note",note}})) return false;
    }
    return !rows.isEmpty();
}

bool readTerms(const QString &path,QJsonArray &rows) {
    const QFileInfo info(path);
    if (!info.isAbsolute() || !info.isFile() || info.isSymLink()
        || info.size()<=0 || info.size()>maxFile) return false;
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly)) return false;
    auto raw=file.read(maxFile+1);
    if (raw.size()!=info.size() || !file.atEnd()) return false;
    QStringDecoder decoder(QStringDecoder::Utf8);
    const QString text=decoder(raw);
    if (decoder.hasError()) return false;
    const auto extension=info.suffix().toLower();
    return extension=="json"?parseJson(text.toUtf8(),rows):
           extension=="txt"?parseText(text,rows):false;
}

struct Merge { QJsonArray rows; int added=0,changed=0,skipped=0; };

bool mergeTerms(const QJsonArray &current,const QJsonArray &incoming,bool update,Merge &out) {
    out.rows=current;
    QHash<QString,int> existing;
    for (int i=0;i<current.size();++i) {
        const auto key=current[i].toObject()["original"].toString().trimmed().toCaseFolded();
        if (key.isEmpty() || existing.contains(key)) return false;
        existing.insert(key,i);
    }
    QSet<QString> incomingKeys;
    for (const auto &entry:incoming) {
        const auto row=entry.toObject();
        const auto key=row["original"].toString().toCaseFolded();
        if (incomingKeys.contains(key)) return false;
        incomingKeys.insert(key);
        if (!existing.contains(key)) {
            out.rows.append(row);
            ++out.added;
        } else if (update) {
            const int index=existing.value(key);
            auto old=out.rows[index].toObject();
            bool changed=false;
            // Keep the exact existing source spelling: version and
            // generation metadata may refer to that term literally.
            for (const auto &field:QStringList{"rus","note"}) {
                if (old[field]!=row[field]) changed=true;
                old[field]=row[field];
            }
            auto keys=row["sort_keys"].toArray();
            keys[0]=old["original"].toString().trimmed().toCaseFolded();
            old["sort_keys"]=keys;
            out.rows[index]=old;
            if (changed) ++out.changed;
            else ++out.skipped;
        } else ++out.skipped;
    }
    return out.rows.size()<=maxTerms;
}

bool externalTarget(const QFileInfo &info) {
    const auto workspace=QDir(qEnvironmentVariable("FULL_CYCLE_DATA_DIR")).canonicalPath();
    const auto parent=info.dir().canonicalPath();
    if (workspace.isEmpty() || parent.isEmpty()) return false;
#ifdef Q_OS_WIN
    constexpr auto compare=Qt::CaseInsensitive;
#else
    constexpr auto compare=Qt::CaseSensitive;
#endif
    // Do not write a missing managed file through the export dialog.
    return parent.compare(workspace,compare)!=0 && !parent.startsWith(workspace+"/",compare);
}

bool exportBytes(const QJsonArray &rows,const QString &suffix,QByteArray &bytes) {
    QJsonArray portable;
    if (suffix=="json") {
        for (const auto &entry:rows) {
            QJsonObject row;
            for (const auto &field:fields) row[field]=entry.toObject()[field];
            portable.append(row);
        }
        bytes=QJsonDocument(portable).toJson(QJsonDocument::Indented);
    } else if (suffix=="txt") {
        for (const auto &entry:rows) {
            QStringList parts;
            for (const auto &field:fields) {
                const auto text=entry.toObject()[field].toString();
                if (text.contains('\t') || text.contains('\r') || text.contains('\n')) return false;
                parts.append(text);
            }
            // TXT readers also support '=' and '=>'; use JSON for terms where
            // that legacy syntax or significant whitespace is ambiguous.
            if (parts[0].startsWith('#') || parts[0].contains('=') || parts[1].contains('=')
                || parts[2].contains('=') || parts[0].trimmed()!=parts[0]
                || parts[1].trimmed()!=parts[1] || parts[2].trimmed()!=parts[2]) return false;
            bytes+=parts.join('\t').toUtf8()+'\n';
        }
    } else return false;
    return bytes.size()<=maxFile;
}
}

void GlossaryPage::importTerms() {
    if (!writable() || dirty_) return;
    const auto options=choose(this,true);
    if (options.path.isEmpty()) return;
    QJsonArray incoming;
    if (!readTerms(options.path,incoming)) {
        QMessageBox::warning(this,"Глоссарий","Импорт отклонён: неверный формат или превышение лимита.");
        return;
    }
    stageIncoming(incoming,options.merge);
}

bool GlossaryPage::stageGenerated(const QJsonArray &terms) {
    QJsonArray incoming;
    for (const auto &term:terms)
        if (!term.isObject() || !append(incoming,term.toObject())) return false;
    if (incoming.isEmpty()) {
        QMessageBox::information(this,"Глоссарий","Обработка завершена, новых подтверждённых терминов нет.");
        return true;
    }
    return stageIncoming(incoming,false);
}

bool GlossaryPage::stageIncoming(const QJsonArray &incoming,bool merge) {
    if (!writable() || dirty_) return false;
    Merge merged;
    if (!mergeTerms(rows_,incoming,merge,merged)) {
        QMessageBox::warning(this,"Глоссарий","Импорт отклонён: дубликаты или превышение лимита.");
        return false;
    }
    if (!merged.added && !merged.changed) {
        QMessageBox::information(this,"Глоссарий","Новых изменений нет. Существующие термины сохранены.");
        return true;
    }
    // Confirm before replacing the UI draft. The existing save action then
    // uses its original revision and transaction/recovery path.
    if (QMessageBox::question(this,"Проверка импорта",
        QString("Добавить: %1\nОбновить: %2\nБез изменений: %3\n\nПодготовить правки для сохранения?")
            .arg(merged.added).arg(merged.changed).arg(merged.skipped),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    if (!writable() || dirty_) return false;
    auto previous=rows_;
    rows_=merged.rows;
    const auto patch=changes();
    if (patch.size()>4096 || QJsonDocument(QJsonObject{{"op","glossary_edit"},
        {"account",account_},{"id",project_},{"source",0},{"revision",revision_},{"changes",patch}})
        .toJson(QJsonDocument::Compact).size()>259800) {
        rows_=previous;
        QMessageBox::warning(this,"Глоссарий","Разделите файл на меньшие партии; изменения не внесены.");
        return false;
    }
    dirty_=!patch.isEmpty();
    page_=0;
    render();
    return true;
}

void GlossaryPage::exportTerms() {
    if (!ready_ || dirty_ || saving_ || awaiting_ || conflict_ || revision_.size()!=64) return;
    const auto options=choose(this,false);
    if (options.path.isEmpty()) return;
    const QFileInfo info(options.path);
    QByteArray bytes;
    if (!info.isAbsolute() || !externalTarget(info) || !exportBytes(baseline_,info.suffix().toLower(),bytes)) {
        QMessageBox::warning(this,"Глоссарий","Выберите новый JSON/TXT вне папки рабочей копии. Для сложных полей используйте JSON.");
        return;
    }
    QFile file(options.path);
    if (!file.open(QIODevice::WriteOnly|QIODevice::NewOnly)) {
        QMessageBox::warning(this,"Глоссарий","Не удалось создать новый файл. Существующие файлы не заменяются.");
        return;
    }
    const bool written=file.write(bytes)==bytes.size() && file.flush();
    file.close();
    if (!written) {
        // This is exclusively the new file created by this operation.
        file.remove();
        QMessageBox::warning(this,"Глоссарий","Экспорт не завершён.");
        return;
    }
    warning_->setText(QString("Экспортировано терминов: %1").arg(baseline_.size()));
}
