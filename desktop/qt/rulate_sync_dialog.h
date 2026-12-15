#pragma once
#include <QString>
#include <QStringList>
class QWidget;
bool runRulateTocSync(const QString &program,const QStringList &scope,qint64 project,QWidget *parent);

bool runRulateReceiptRecovery(const QString &program,const QStringList &scope,qint64 project,
                             qint64 source,qint64 index,bool paid,bool delayed,QWidget *parent);
