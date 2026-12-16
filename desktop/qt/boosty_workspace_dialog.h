#pragma once
#include <QDialog>
#include <QJsonObject>
#include <QJsonArray>
#include <QPointer>
#include <QStringList>

bool runBoostyWorkspaceQueue(const QString &program,const QStringList &scope,
    const QJsonObject &selection,const QJsonObject &review,QWidget *parent,
    QPointer<QDialog> &active,bool &uncertain);

QJsonObject chooseBoostyEvidence(QWidget *parent,const QString &creator);
QJsonObject boostyClock();
bool runBoostyWorkspaceJob(const QString &program,const QStringList &args,
    const QJsonObject &request,const QString &action,qint64 account,
    qint64 project,const QJsonArray &ordered,QWidget *parent,
    QPointer<QDialog> &active,bool &uncertain);
