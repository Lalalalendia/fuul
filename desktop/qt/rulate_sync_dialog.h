#pragma once
#include <QString>
#include <QStringList>
class QWidget;
bool runRulateTocSync(const QString &program,const QStringList &scope,qint64 project,QWidget *parent);
