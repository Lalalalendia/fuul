#include "card_metrics.h"
#include <QJsonDocument>
#include <QLocale>
#include <utility>

namespace {
QString text(const QJsonValue &v, const QString &fallback = "—") {
    const auto value = v.toVariant().toString();
    return value.isEmpty() ? fallback : value;
}
QString integer(qint64 value) {
    return QLocale(QLocale::English, QLocale::UnitedStates).toString(value).replace(',', ' ');
}
QString money(const QJsonValue &value) {
    return QLocale(QLocale::English, QLocale::UnitedStates).toString(value.toDouble(), 'f', 2).replace(',', ' ');
}
QString tokens(qint64 value) {
    if (value >= 1000000) return QString::number(double(value)/1000000.0, 'f', 2) + "M";
    if (value >= 1000) return QString::number(double(value)/1000.0, 'f', 1) + "k";
    return QString::number(value);
}
}

MetricsTable::MetricsTable(QStringList headers, QStringList keys, QObject *parent, bool newestFirst)
    : QAbstractTableModel(parent), headers_(std::move(headers)), keys_(std::move(keys)), newestFirst_(newestFirst) {}

int MetricsTable::rowCount(const QModelIndex &parent) const {
    return parent.isValid() ? 0 : int(rows_.size());
}
int MetricsTable::columnCount(const QModelIndex &parent) const {
    return parent.isValid() ? 0 : int(headers_.size());
}
QVariant MetricsTable::headerData(int section, Qt::Orientation orientation, int role) const {
    if (role == Qt::DisplayRole && orientation == Qt::Horizontal && section >= 0 && section < headers_.size())
        return headers_[section];
    return {};
}
QVariant MetricsTable::data(const QModelIndex &index, int role) const {
    if (!index.isValid() || index.row() >= rows_.size() || index.column() >= keys_.size()) return {};
    const auto row = rows_.at(newestFirst_ ? rows_.size()-1-index.row() : index.row()).toObject();
    const auto key = keys_[index.column()];
    const auto value = row[key];
    if (role == Qt::TextAlignmentRole && index.column() > 0) return int(Qt::AlignCenter);
    if (role == Qt::ToolTipRole && row.contains("owner_project_id")) {
        QStringList ids;
        const auto all = row["chapter_ids"].toArray();
        for (int i=0; i<qMin(40, int(all.size())); ++i) ids << QString::number(all[i].toInteger());
        auto tip = QString("Локальный проект #%1").arg(row["owner_project_id"].toInteger());
        if (!ids.isEmpty()) tip += "\nRulate chapter IDs: " + ids.join(", ");
        if (all.size() > 40) tip += QString(", … ещё %1").arg(all.size()-40);
        return tip;
    }
    if (role != Qt::DisplayRole) return {};
    if (key == "income" || key == "author_support") return money(value);
    if (key == "bookmarks_new" || key == "bookmarks_total") return integer(value.toInteger());
    if (value.isDouble()) return QString::number(value.toInteger());
    if (key == "owner_title") return text(value, QString("Проект #%1").arg(row["owner_project_id"].toInteger()));
    return text(value, key == "last_updated" ? "—" : "0");
}
void MetricsTable::setRows(QJsonArray rows) {
    beginResetModel();
    rows_ = std::move(rows);
    endResetModel();
}

CardMetrics::CardMetrics(QTabWidget *tabs, const QString &backend, const QString &database,
                         qint64 account, qint64 project, QObject *parent)
    : QObject(parent), backend_(backend), database_(database), account_(account), project_(project) {
    const int adsIndex = tabs->addTab(buildAds(), "Реклама");
    const int statsIndex = tabs->addTab(buildStatistics(), "Статистика");
    tabs->addTab(buildTasks(), "Задачи");
    process_ = new OwnedReadProcess(this);
    timeout_ = new QTimer(this);
    timeout_->setSingleShot(true);
    connect(timeout_, &QTimer::timeout, this, [this] {
        failure();
        process_->kill();
    });
    connect(process_, qOverload<int,QProcess::ExitStatus>(&QProcess::finished), this, &CardMetrics::receive);
    connect(process_, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) {
        if (pending_) failure();
    });
    connect(process_, &QProcess::readyReadStandardError, this, [this] { process_->readAllStandardError(); });
    connect(process_, &QProcess::readyReadStandardOutput, this, [this] {
        if (process_->bytesAvailable() > 64*1024*1024) {
            failure();
            process_->kill();
        }
    });
    connect(tabs, &QTabWidget::currentChanged, this, [this, adsIndex, statsIndex](int index) {
        if ((index == adsIndex || index == statsIndex) && !loaded_) load();
    });
    connect(refresh_, &QPushButton::clicked, this, &CardMetrics::load);
    connect(adRefresh_, &QPushButton::clicked, this, &CardMetrics::load);
    const auto edit=[this](qint64 project) {
        if (!adFresh_ || !adLocal_ || adActing_ || pending_ || !editAds_) return;
        adActing_=true;
        renderAdvertisingAccess();
        const bool changed=editAds_(project);
        adActing_=false;
        if (changed) refreshAdvertising();
        renderAdvertisingAccess();
    };
    connect(adBook_,&QPushButton::clicked,this,[this,edit]{edit(project_);});
    connect(adPool_,&QPushButton::clicked,this,[edit]{edit(0);});
    connect(adMaintain_,&QPushButton::clicked,this,[this]{
        if (!adFresh_ || !adRemote_ || adActing_ || pending_ || !maintainAds_) return;
        adActing_=true;
        renderAdvertisingAccess();
        maintainAds_();
        adActing_=false;
        renderAdvertisingAccess();
    });
    renderAdvertisingAccess();
}

void CardMetrics::configureAdvertising(std::function<bool(qint64)> edit,std::function<void()> maintain) {
    editAds_=std::move(edit);
    maintainAds_=std::move(maintain);
    renderAdvertisingAccess();
}

void CardMetrics::setAdvertisingAccess(bool local,bool remote) {
    adLocal_=local;
    adRemote_=remote;
    renderAdvertisingAccess();
}

void CardMetrics::refreshAdvertising() {
    adFresh_=false;
    loaded_=false;
    renderAdvertisingAccess();
    load();
}

void CardMetrics::renderAdvertisingAccess() {
    const bool ready=adFresh_ && !pending_ && !adActing_;
    adBook_->setEnabled(ready && adLocal_ && bool(editAds_));
    adPool_->setEnabled(ready && adLocal_ && bool(editAds_));
    adMaintain_->setEnabled(ready && adRemote_ && bool(maintainAds_));
    adRefresh_->setEnabled(!pending_ && !adActing_);
}

void CardMetrics::setLoading(bool loading) {
    pending_ = loading;
    refresh_->setEnabled(!loading);
    adProgress_->setVisible(loading);
    renderAdvertisingAccess();
    if (loading) {
        adStatus_->setText("Чтение сохранённых данных…");
        statsStatus_->setText("Чтение сохранённых данных…");
    }
}
void CardMetrics::load() {
    if (pending_ || process_->state() != QProcess::NotRunning) return;
    setLoading(true);
    process_->setProgram(backend_);
    process_->setArguments({"--card-metrics",database_,QString::number(account_),QString::number(project_)});
    timeout_->start(15000);
    process_->start();
}
void CardMetrics::failure() {
    timeout_->stop();
    adFresh_=false;
    setLoading(false);
    const auto status = loaded_ ? "Ошибка чтения · показан предыдущий снимок" : "Не удалось прочитать данные";
    adStatus_->setText(status);
    statsStatus_->setText(status);
}
void CardMetrics::receive(int code, QProcess::ExitStatus status) {
    if (!pending_) return;
    timeout_->stop();
    const auto bytes = process_->readAllStandardOutput();
    QJsonParseError error;
    const auto doc = QJsonDocument::fromJson(bytes, &error);
    const auto value = doc.object();
    if (code != 0 || status != QProcess::NormalExit || bytes.size() > 64*1024*1024 ||
        error.error != QJsonParseError::NoError || !doc.isObject() ||
        value["project_id"].toInteger() != project_ || value["account_id"].toInteger(-1) != account_ ||
        !value["advertising"].isObject() || !value["statistics"].isObject()) {
        failure();
        return;
    }
    showAds(value["advertising"].toObject());
    showStatistics(value);
    loaded_ = true;
    adFresh_ = true;
    setLoading(false);
}

void CardMetrics::showAds(const QJsonObject &data) {
    adTitle_->setText(text(data["ad_title"], ""));
    newBook_->setChecked(data["ads_is_new"].toBool());
    newExcluded_->setChecked(data["ads_new_excluded"].toBool());
    auto mode = QString("Все книги");
    if (data["ads_pool_mode"].toString() == "new") {
        const auto minimum = data["ads_new_min_book_id"].toInteger();
        mode = minimum > 0 ? QString("Новые книги · ID Rulate от %1 или тег «новая»").arg(minimum)
                           : QString("Новые книги · только тег «новая»");
    }
    mode_->setText("Пул аккаунта: " + mode);
    const auto count = data["usage_count"].toInteger();
    pool_->setText(QString("%1 · используется в %2 главах").arg(text(data["pool_reason"], "в пуле аккаунта")).arg(count));
    if (data["ads_excluded"].toBool()) pool_->setText(pool_->text()+" · исключена вручную");
    mapping_->setText(QString("Собственные рекламные блоки: mapping %1 | к обновлению %2")
                          .arg(data["mapped_chapters"].toInteger()).arg(data["pending_regen"].toInteger()));
    const auto rows = data["usage_projects"].toArray();
    qint64 pending = 0;
    for (const auto &row : rows) pending += row.toObject()["pending_regen"].toInteger();
    usage_->setText(QString("Рекламируется в проектах: %1 · глав: %2 · из них ждут обновления: %3")
                        .arg(rows.size()).arg(count).arg(pending));
    adRows_->setRows(rows);
    adStatus_->setText("Сохранённые данные · изменения через настройки");
}

void CardMetrics::showStatistics(const QJsonObject &value) {
    const auto statistics = value["statistics"].toObject();
    const auto data = statistics["summary"].toObject();
    const auto daily = statistics["daily"].toArray();
    const auto points = statistics["bookmarks"].toArray();
    const auto total = points.isEmpty() ? 0 : points.last().toObject()["bookmarks_total"].toInteger();
    const auto title = text(value["title_ru"], QString("Проект %1").arg(project_));
    const auto book = value["rulate_book_id"].toInteger();
    scope_->setText(book > 0 ? QString("%1 · Rulate ID %2").arg(title).arg(book) : title);
    for (const auto &key : QStringList{"income_today","income_7d","income_30d","income_all"})
        values_.value(key)->setText(money(data[key]));
    for (const auto &key : QStringList{"views_30d","purchases_30d","subscriptions_30d","api_requests","rulate_chapters","delayed_chapters"})
        values_.value(key)->setText(integer(data[key].toInteger()));
    values_.value("bookmarks_total")->setText(integer(total));
    values_.value("api_total_tokens")->setText(tokens(data["api_total_tokens"].toInteger()));
    values_.value("last_stat_date")->setText(text(data["last_stat_date"]));
    values_.value("last_synced_at")->setText(text(data["last_synced_at"]).replace('T',' ').left(19));
    values_.value("last_error")->setText(text(data["last_error"]));
    dailyRows_->setRows(daily);
    bookmarkRows_->setRows(points);
    chart_->setPoints(points);
    statsStatus_->setText(QString("Дней статистики: %1 · накоплено закладок: %2").arg(integer(daily.size()),integer(total)));
}

void CardMetrics::setTasks(const TaskSnapshot &snapshot) {
    taskSnapshot_=snapshot;
    renderTasks();
}

void CardMetrics::renderTasks() {
    const auto &snapshot=taskSnapshot_;
    const auto filter=taskFilter_->currentIndex();
    QStringList rows;
    for (const auto &row:snapshot.rows) {
        const bool include=filter==0 || (filter==1 && row.state==TaskState::Waiting)
            || (filter==2 && row.state==TaskState::Running)
            || (filter==3 && row.state==TaskState::Success)
            || (filter==4 && row.state==TaskState::Held)
            || (filter==5 && row.state==TaskState::Stopped)
            || (filter==6 && snapshot.kind=="Глоссарий")
            || (filter==7 && snapshot.kind=="Перевод");
        if (include) rows.append(row.label+" · "+taskStateText(row.state));
    }
    taskRows_->setStringList(rows);
    taskFilter_->setEnabled(!snapshot.rows.isEmpty());
    taskStatus_->setText(snapshot.status.isEmpty()?"Нет заданий в текущем сеансе":
        (snapshot.source>0?QString("Источник #%1 · ").arg(snapshot.source):QString())+snapshot.status);
    taskExecutor_->setText(snapshot.executor.isEmpty()?"Gemini Translator: состояние не проверено":snapshot.executor);
    taskNetwork_->setText("Сеть: "+(snapshot.network.isEmpty()?QString("Не проверялась"):snapshot.network));
    const bool known=snapshot.done>=0 && snapshot.total>0 && snapshot.done<=snapshot.total;
    taskProgress_->setVisible(known);
    if (known) {
        taskProgress_->setRange(0,snapshot.total);
        taskProgress_->setFormat(snapshot.progressFormat);
        taskProgress_->setValue(snapshot.done);
    }
}
