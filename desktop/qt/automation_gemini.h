#pragma once
#include <QJsonObject>
#include <functional>

class Window;
using QueuePreparationRead = std::function<QJsonObject()>;

void runQueuedGemini(Window &host,const QJsonObject &request,const QueuePreparationRead &read);
