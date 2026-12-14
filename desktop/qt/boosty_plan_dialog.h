#pragma once
#include <QJsonArray>
#include <QStringList>

class QWidget;

// Local queue only. Does not launch a browser or create remote receipts.
bool runBoostyPlanDialog(const QString &program,const QStringList &scope,
                         qint64 source,const QJsonArray &indexes,QWidget *parent);
