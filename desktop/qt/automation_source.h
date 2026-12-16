#pragma once
#include <QJsonObject>
#include <QPointer>
#include <QStringList>

class QDialog;
class QWidget;

QJsonObject firstPendingAutoBook(const QJsonObject &review);
bool runQueuedSource(const QString &program,const QStringList &ownerScope,qint64 run,
                     const QJsonObject &review,QWidget *parent,QPointer<QDialog> &job,bool &uncertain);
