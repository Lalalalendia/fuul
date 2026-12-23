#pragma once
#include <QJsonArray>
#include <QJsonObject>
#include <QList>
#include <QString>
#include <functional>
#include <utility>

// Read-only operator projection: never contains keys, prompts, source text,
// raw provider errors or authority to send/retry a request.
enum class TaskState { Waiting, Running, Success, Held, Stopped };

struct TaskRow {
    QString label;
    TaskState state = TaskState::Waiting;
};

struct TaskSnapshot {
    QString kind, executor, status, network;
    QString progressFormat = "Сохранено %v / %m";
    TaskState state = TaskState::Waiting;
    QList<TaskRow> rows;
    qint64 source = 0;
    int done = -1, total = 0; // -1: unknown, never present as zero
};

using TaskObserver = std::function<void(const TaskSnapshot&)>;

inline QString taskStateText(TaskState state) {
    switch (state) {
    case TaskState::Waiting: return "Ожидание";
    case TaskState::Running: return "В работе";
    case TaskState::Success: return "Подтверждено";
    case TaskState::Held: return "Требует проверки";
    case TaskState::Stopped: return "Остановлено";
    }
    return {};
}

inline QList<TaskRow> chapterTaskRows(const QJsonArray &chapters,int done,int active,TaskState remaining) {
    QList<TaskRow> rows;
    for (int i=0;i<chapters.size();++i) {
        const auto id=chapters[i].toObject()["chapter_index"].toInteger();
        const auto state=done>=0 && i<done?TaskState::Success:
            (done>=0 && i<done+active?TaskState::Running:remaining);
        rows.append(TaskRow{QString("Глава #%1").arg(id),state});
    }
    return rows;
}
