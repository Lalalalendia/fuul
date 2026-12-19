//! Review the exact advertisement plan before admitting any browser worker.
#include "erolate_workspace.h"
#include <QDialogButtonBox>
#include <QHeaderView>
#include <QInputDialog>
#include <QLabel>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QStringList>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
QString reason(const QString &code) {
    if (code=="RECONCILE_REQUIRED") return "Сначала сверить прошлую отправку";
    if (code=="ALREADY_CURRENT") return "Актуальный блок уже подтверждён";
    if (code=="INVALID_CHAPTER_URL") return "Некорректная ссылка главы";
    if (code=="NO_ACTIVE_MATCH") return "Нет активного сопоставления";
    if (code=="NO_ELIGIBLE_CHAPTER") return "Нет подходящих глав";
    return "Требуется проверка";
}

struct Decision {
    bool batch=false;
    QJsonObject recovery;
};

Decision showPlan(const QJsonObject &plan,QWidget *parent) {
    Decision decision;
    QDialog dialog(parent);
    dialog.setObjectName("erolate_ad_plan_dialog");
    dialog.setWindowTitle("Erolate — предварительный план рекламы");
    dialog.resize(980,670);
    auto *layout=new QVBoxLayout(&dialog);
    const auto tasks=plan["tasks"].toArray(),skipped=plan["skipped"].toArray();
    auto *summary=new QLabel(QString("Готовых глав: %1. Пропущено: %2. Книг в пуле: %3. "
        "До подтверждения на сайте ничего не меняется.").arg(tasks.size())
        .arg(skipped.size()).arg(plan["pool_size"].toInteger()));
    summary->setWordWrap(true);
    summary->setTextFormat(Qt::PlainText);
    layout->addWidget(summary);
    auto *table=new QTableWidget(tasks.size()+skipped.size(),5);
    table->setObjectName("erolate_ad_plan_rows");
    table->setHorizontalHeaderLabels({"Проект","Глава","Доступ","Книги Erolate","Состояние"});
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setSelectionBehavior(QAbstractItemView::SelectRows);
    table->setSelectionMode(QAbstractItemView::SingleSelection);
    table->horizontalHeader()->setSectionResizeMode(4,QHeaderView::Stretch);
    layout->addWidget(table,2);
    int index=0;
    for (const auto &value:tasks) {
        const auto row=value.toObject();
        QStringList ids;
        for (const auto &id:row["advertised_book_ids"].toArray()) ids<<QString::number(id.toInteger());
        const auto access=row["is_delayed"]==1?"Отложенная":row["is_paid"]==1?"Платная":"Бесплатная";
        const QStringList values{row["project_title"].toString(),
            QString("%1 — %2").arg(row["chapter_id"].toInteger()).arg(row["chapter_title"].toString()),
            access,ids.join(", "),"Готово к размещению"};
        for (int col=0;col<values.size();++col) table->setItem(index,col,new QTableWidgetItem(values[col]));
        ++index;
    }
    for (const auto &value:skipped) {
        const auto row=value.toObject();
        const QStringList values{QString::number(row["project_id"].toInteger()),
            row["chapter_id"].toInteger()>0?QString::number(row["chapter_id"].toInteger()):QString("—"),
            "—","—",reason(row["reason"].toString())};
        for (int col=0;col<values.size();++col) table->setItem(index,col,new QTableWidgetItem(values[col]));
        ++index;
    }
    auto *html=new QPlainTextEdit;
    html->setObjectName("erolate_ad_html");
    html->setReadOnly(true);
    html->setPlaceholderText("Выберите готовую главу, чтобы увидеть ссылку, SHA-256 и исходный HTML.");
    layout->addWidget(html,1);
    QObject::connect(table,&QTableWidget::itemSelectionChanged,&dialog,[=]{
        const int row=table->currentRow();
        if (row<0 || row>=tasks.size()) { html->clear(); return; }
        const auto item=tasks[row].toObject();
        html->setPlainText(item["chapter_url"].toString()+"\nSHA-256: "+item["html_hash"].toString()
            +"\n\n"+item["html"].toString());
    });
    if (!tasks.isEmpty()) table->selectRow(0);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Close);
    auto *apply=buttons->addButton("Разместить готовые главы",QDialogButtonBox::ActionRole);
    auto *recover=buttons->addButton("Сверить прошлую отправку",QDialogButtonBox::ActionRole);
    apply->setObjectName("erolate_ad_apply");
    recover->setObjectName("erolate_ad_reconcile");
    apply->setAutoDefault(false);
    recover->setAutoDefault(false);
    apply->setEnabled(!tasks.isEmpty() && tasks.size()<=5000 && plan["site_user"].toInteger()>0);
    const auto selectedRecovery=[=]{
        const int row=table->currentRow()-tasks.size();
        if (row<0 || row>=skipped.size()) return QJsonObject{};
        const auto item=skipped[row].toObject();
        return item["reason"]=="RECONCILE_REQUIRED" && item["project_id"].toInteger()>0
            && item["chapter_id"].toInteger()>0?item:QJsonObject{};
    };
    recover->setEnabled(!selectedRecovery().isEmpty() && plan["site_user"].toInteger()>0);
    QObject::connect(table,&QTableWidget::itemSelectionChanged,&dialog,[=]{
        recover->setEnabled(!selectedRecovery().isEmpty() && plan["site_user"].toInteger()>0);
    });
    QObject::connect(apply,&QPushButton::clicked,&dialog,[&]{
        decision.batch=true;
        dialog.accept();
    });
    QObject::connect(recover,&QPushButton::clicked,&dialog,[&]{
        decision.recovery=selectedRecovery();
        if (!decision.recovery.isEmpty()) dialog.accept();
    });
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addWidget(buttons);
    if (dialog.exec()!=QDialog::Accepted) return {};
    return decision;
}
}

void ErolateWorkspace::previewAds() {
    if (!ads_->isEnabled()) return;
    const auto project=selectedProject()["id"].toInteger();
    QStringList scopes{"Все активные сопоставления (до 1000 книг, 5000 глав)"};
    if (project>0) scopes.prepend("Только выбранная книга");
    bool ok=false;
    const auto scope=QInputDialog::getItem(this,"Объём плана","Книги:",scopes,0,false,&ok);
    if (!ok || closing_) return;
    QJsonArray ids;
    if (project>0 && scope==scopes.front() && scopes.size()==2) ids.append(project);
    else {
        for (const auto &value:snapshot_["selected"].toObject()["matches"].toArray()) {
            const auto row=value.toObject();
            if (row["active"]==1 && row["excluded"]==0) ids.append(row["project_id"]);
        }
    }
    if (ids.isEmpty() || ids.size()>1000) {
        status_->setText("Выберите одну книгу или не более 1000 активных сопоставлений.");
        return;
    }
    const QStringList names{"Последняя бесплатная","Первая бесплатная",
        "Последняя доступная (включая платные)","Первая доступная (включая платные)",
        "Все существующие (включая платные и отложенные)"};
    const QStringList modes{"last_free","first_free","last_all","first_all","all_chapters"};
    const auto choice=QInputDialog::getItem(this,"Главы для рекламы","Режим:",names,0,false,&ok);
    if (!ok || closing_) return;
    const auto index=names.indexOf(choice);
    if (index<0) return;
    const auto chosen=link();
    const auto plan=call({{"action","ad_preview"},{"link",chosen},{"mode",modes[index]},{"projects",ids}});
    if (closing_ || plan["status"]!="REVIEWED" || plan["account"].toInteger()!=owner_
        || plan["link_id"].toInteger()!=chosen || plan["remote_writes"]!=0
        || !plan["tasks"].isArray() || !plan["skipped"].isArray()
        || plan["fingerprint"].toString().size()!=64) return;
    const auto decision=showPlan(plan,this);
    if (!closing_ && (decision.batch || !decision.recovery.isEmpty())) runAds(plan,ids,decision.recovery);
}
