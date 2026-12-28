using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using MFAAvalonia.Views.Pages.Hif;
using System;

namespace MFAAvalonia.Helper;

/// <summary>任务设置中「HIF本战」的策略入口：一个按钮，跳转到「HIF 策略」页并切到任务所选职业。</summary>
public static class HifStrategyLinks
{
    public const string Tag = "hif-strategy-links";

    /// <summary>任务选项名对应的策略面板；不是策略入口选项时返回 null。</summary>
    public static HifStrategyTab? TabOf(string? legacyOptionName) => legacyOptionName switch
    {
        "HIF战斗出牌优先级配置" => HifStrategyTab.Priority,
        _ => null
    };

    public static Control Create(Func<string> profession)
    {
        // 与其他任务选项同样的一行：名称在左，按钮在右；页面打开后停在上次所在的标签。
        // 任务运行中允许随时进入「HIF 策略」页修改并保存（下次重新开始任务时生效），不绑定 Idle 禁用。
        var button = new Button { Content = "HIF 策略", Padding = new Thickness(16, 4), VerticalAlignment = VerticalAlignment.Center };
        ToolTip.SetTip(button, "打开「HIF 策略」页，按「角色职业」所选职业编辑本战流程、出牌优先级、获取与定制、授业换出卡、出牌编排和饮料；任务运行中也可随时修改并保存，下次重新开始任务时生效。");
        button.Click += (_, _) =>
        {
            var selected = profession();
            LoggerHelper.UserAction("打开 HIF 策略页", $"职业={selected}", operation: "HifStrategyPage");
            HifStrategyView.Navigate(selected);
        };
        var section = new DockPanel { Margin = new Thickness(10, 8), Tag = Tag };
        DockPanel.SetDock(button, Dock.Right);
        section.Children.Add(button);
        section.Children.Add(new TextBlock { Text = "策略配置", VerticalAlignment = VerticalAlignment.Center });
        return section;
    }
}
