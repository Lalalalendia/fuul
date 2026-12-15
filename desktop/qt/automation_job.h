#pragma once
#include <QDialog>
#include <QJsonObject>
#include <QPointer>
#include <QStringList>

bool runNativeAutoJob(const QString &program,const QStringList &args,
                      qint64 run,const QJsonObject &review,QWidget *parent,
                      QPointer<QDialog> &active,bool &uncertain);
