using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using MFAAvalonia.Views.Pages.Hif;
using System;

namespace MFAAvalonia.Helper;

public static class HifStrategyLinks
{
    public const string Tag = "hif-strategy-links";

    public static HifStrategyTab? TabOf(string? legacyOptionName) => legacyOptionName switch
    {
        "HIF战斗出牌优先级配置" => HifStrategyTab.Priority,
        _ => null
    };

    public static Control Create(Func<string> profession) => Create(profession, labelPanel: null);

    public static Control Create(Func<string> profession, Control? labelPanel)
    {
        // 不绑定 Idle 禁用，允许任务运行中打开策略页。
        var button = new Button { Content = "HIF 策略", Padding = new Thickness(16, 4), VerticalAlignment = VerticalAlignment.Center };
        ToolTip.SetTip(button, "打开「HIF 策略」页编辑当前职业策略；运行中也可修改，下次重新开始任务时生效。");
        button.Click += (_, _) => HifStrategyView.Navigate(profession());
        var section = new DockPanel { Margin = new Thickness(12, 6), Tag = Tag };
        DockPanel.SetDock(button, Dock.Right);
        section.Children.Add(button);
        if (labelPanel != null)
        {
            labelPanel.VerticalAlignment = VerticalAlignment.Center;
            section.Children.Add(labelPanel);
        }
        else
        {
            section.Children.Add(new TextBlock { Text = "HIF 策略配置", VerticalAlignment = VerticalAlignment.Center });
        }
        return section;
    }
}
