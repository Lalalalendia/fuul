#pragma once
#include <QString>
class QWidget;

// Suggest a driver on PATH, but do not execute or approve it until the
// user confirms the file. Store the exact approval outside the database.
QString suggestedRulateDriver();
QString approvedRulateDriver(const QString &workspace);
bool rememberRulateDriver(const QString &workspace,const QString &selected);
QString chooseRulateDriver(const QString &workspace,QWidget *parent);
