#pragma once
#include <QString>
class QWidget;

// Store explicit executable approval outside the imported database. Never
// search PATH or execute a candidate merely because its name matches.
QString suggestedRulateDriver();
QString approvedRulateDriver(const QString &workspace);
bool rememberRulateDriver(const QString &workspace,const QString &selected);
QString chooseRulateDriver(const QString &workspace,QWidget *parent);
