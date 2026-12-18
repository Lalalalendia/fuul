#include "window.h"
#include <QDialogButtonBox>
#include <QEventLoop>
#include <QFormLayout>
#include <QHeaderView>
#include <QLineEdit>
#include <QMessageBox>
#include <QTableWidget>
#include <QVBoxLayout>

QJsonObject Window::requestWorkspaceKeys(QJsonObject request) {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()
        || backend_.state()!=QProcess::Running) return {};
    workspaceKeysReply_={};
    registryOperation_="workspace_keys";
    request["op"]=registryOperation_;
    ++epoch_;
    updateRegistryActions();
    // The existing bridge joins its scoped writer before replying. No GUI
    // timeout may kill a writer while settings.json is being replaced.
    QEventLoop loop;
    QTimer monitor;
    monitor.setInterval(25);
    connect(&monitor,&QTimer::timeout,&loop,[&] {
        if (registryOperation_.isEmpty() || failed_) loop.quit();
    });
    send(request);
    if (!registryOperation_.isEmpty() && !failed_) {
        monitor.start();
        loop.exec(QEventLoop::ExcludeUserInputEvents);
    }
    const auto reply=workspaceKeysReply_;
    workspaceKeysReply_={};
    return reply;
}

namespace {
QString authLabel(const QJsonObject &key) {
    if (!key["valid_format"].toBool()) return "Некорректный формат";
    if (key["history_pending"].toBool()) return "Требуется перенос истории";
    if (key["auth"]=="verified") return "Проверен";
    if (key["auth"]=="rejected") return "Отклонён";
    return "Не проверен";
}
}

void Window::openWorkspaceKeys(QWidget *parent) {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    QDialog dialog(parent?parent:this);
    dialog.setObjectName("workspace_keys_dialog");
    dialog.setWindowTitle("Настройки Gemini");
    dialog.resize(650,440);
    auto *layout=new QVBoxLayout(&dialog);
    auto *note=new QLabel("Ключи сохраняются только в локальной копии settings.json в исходном формате Python. "
        "Список показывает идентификатор SHA-256, а не ключ. "
        "Здесь не отправляются запросы Gemini; проверка авторизации происходит при реальном использовании.");
    note->setWordWrap(true);
    layout->addWidget(note);
    auto *table=new QTableWidget(0,2);
    table->setObjectName("workspace_keys_table");
    table->setHorizontalHeaderLabels({"Идентификатор","Статус"});
    table->setSelectionBehavior(QAbstractItemView::SelectRows);
    table->setSelectionMode(QAbstractItemView::SingleSelection);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    layout->addWidget(table,1);
    auto *form=new QFormLayout;
    auto *secret=new QLineEdit;
    secret->setObjectName("workspace_key_secret");
    secret->setEchoMode(QLineEdit::Password);
    secret->setMaxLength(512);
    form->addRow("Новый ключ:",secret);
    auto *initialize=new QCheckBox("Первый ключ: создать новый пустой журнал RPD");
    initialize->setObjectName("workspace_key_initialize");
    form->addRow(initialize);
    layout->addLayout(form);
    auto *status=new QLabel;
    status->setObjectName("workspace_keys_status");
    status->setWordWrap(true);
    layout->addWidget(status);
    auto *add=new QPushButton("Добавить ключ");
    add->setObjectName("workspace_key_add");
    auto *remove=new QPushButton("Удалить выбранный ключ");
    remove->setObjectName("workspace_key_remove");
    auto *migrate=new QPushButton("Перенести старую историю квот");
    migrate->setObjectName("workspace_key_migrate");
    for (auto *button:{add,remove,migrate}) {
        button->setAutoDefault(false);
        layout->addWidget(button);
    }
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Close);
    layout->addWidget(buttons);
    connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    bool ledgerPresent=false;
    const auto show=[&](const QJsonObject &reply) {
        if (!reply["saved"].toBool() || reply["provider_starts"].toInteger(-1)!=0) {
            status->setText("Не сохранено. Проверьте формат, дубликаты, историю квот и наличие незакрытого задания.");
            return false;
        }
        const auto keys=reply["keys"].toArray();
        table->setRowCount(0);
        for (const auto &entry:keys) {
            const auto key=entry.toObject();
            const auto id=key["id"].toString();
            if (id.size()!=64) continue;
            const int row=table->rowCount();
            table->insertRow(row);
            auto *item=new QTableWidgetItem("…"+id.right(12));
            item->setData(Qt::UserRole,id);
            table->setItem(row,0,item);
            table->setItem(row,1,new QTableWidgetItem(authLabel(key)));
        }
        const bool ledger=reply["ledger_present"].toBool();
        ledgerPresent=ledger;
        initialize->setEnabled(!ledger && keys.isEmpty());
        initialize->setChecked(false);
        migrate->setEnabled(ledger && !keys.isEmpty());
        remove->setEnabled(ledger && table->currentRow()>=0);
        status->setText(ledger?"Локальный журнал RPD найден. Запросы не отправлены.":
            (keys.isEmpty()?"Новый журнал можно создать при добавлении первого ключа. Прежняя история не восстанавливается.":
             "HOLD: отсутствует журнал существующих ключей. Восстановите оригинальный журнал; обнуление запрещено."));
        return true;
    };
    add->setEnabled(false);
    remove->setEnabled(false);
    migrate->setEnabled(false);
    initialize->setEnabled(false);
    const bool ready=show(requestWorkspaceKeys({{"action","list"}}));
    add->setEnabled(ready);
    connect(table,&QTableWidget::itemSelectionChanged,&dialog,[&] {
        remove->setEnabled(ready && ledgerPresent && table->currentRow()>=0);
    });
    connect(add,&QPushButton::clicked,&dialog,[&] {
        const auto input=secret->text().trimmed();
        if (input.isEmpty()) return;
        const auto reply=requestWorkspaceKeys({{"action","add"},{"key",input},
            {"initialize_empty_ledger",initialize->isChecked()}});
        secret->clear();
        show(reply);
    });
    connect(remove,&QPushButton::clicked,&dialog,[&] {
        const auto *item=table->item(table->currentRow(),0);
        if (!item) return;
        const auto id=item->data(Qt::UserRole).toString();
        if (QMessageBox::question(&dialog,"Удалить ключ",
            "Удалить ключ из локального списка? История запросов и использованная квота сохранятся.",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
        show(requestWorkspaceKeys({{"action","remove"},{"id",id}}));
    });
    connect(migrate,&QPushButton::clicked,&dialog,[&] {
        if (QMessageBox::question(&dialog,"Перенос истории",
            "Перенести старые записи из settings.json в существующий SQLite-журнал? "
            "Повторный перенос не дублирует записи. Запросы не отправляются.",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
        show(requestWorkspaceKeys({{"action","migrate"}}));
    });
    dialog.exec();
}
