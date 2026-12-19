#pragma once
#include <QJsonObject>
class QWidget;

// Pure local draft: no provider, credential reads or persistent writes.
bool editLiveTranslationSettings(const QJsonObject &original,QJsonObject &draft,QWidget *parent);
