using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using MFAAvalonia.Helper;
using System;
using System.Collections.Generic;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed class HifCardLibraryView : UserControl
{
    private static readonly (HifLibraryTarget Target, string Label)[] Targets =
    [
        (HifLibraryTarget.Priority, "出牌优先级"),
        (HifLibraryTarget.Acquisition, "获取与定制"),
        (HifLibraryTarget.SwapOut, "授业换出卡")
    ];

    private readonly HifPriorityPanel _cards;
    private readonly HifCustomCardPanel _custom;
    private readonly Func<string> _profession;
    private readonly HifSegmented _target = new(Targets.Select(item => item.Label));
    private readonly HifCardPicker _picker;
    private readonly IReadOnlyList<HifLibraryCard> _all;

    public HifLibraryTarget Target { get; private set; } = HifLibraryTarget.Priority;

    public const string Legend = "角标：出=优先级 · 获=优先获取 · 定=定制 · 换=换出 · 高亮框=已选";

    public IReadOnlyList<HifLibraryCard> Visible => _picker.Visible;

    public static string HelpText =>
        "点卡增删\n先选择目标名单，点卡加入、再点移出；出牌编排请在「出牌编排」标签配置。\n\n" +
        "获取与定制\n可定制卡加入后默认关闭「优先获取」，无定制项的卡默认开启；再次点击同时移出获取与定制名单。\n\n" +
        "默认筛选\n默认只显示当前职业对应计划与不限卡；关闭筛选栏中的「只看XX与不限」开关可查看全部卡牌。\n\n" +
        "分区与排序\n默认仿官方 P図鑑 按「稀有度 → 来源（基本/培育 → 支援 → 偶像卡）」分区排列（烦恼卡归入末尾）：培育/基本卡区内按「卡种（A→M）→ 计划（不限→感性→理性→非凡）→ 编号」排序，支援/偶像卡区内按「计划 → 编号」排序以保持同偶像/同系列成组卡紧挨；开启「同计划已用置顶」时，当前职业与同计划另一职业已用卡作为顶部独立小节置顶且不与下方重复（两侧均未配卡时自动隐藏该开关）；切换排序为「最新优先」可在各分区内直接按新卡编号靠前排列。修改后请点击顶部「保存」。";

    public HifCardLibraryView(HifPriorityPanel cards, HifCustomCardPanel custom, Func<string> profession)
    {
        _cards = cards;
        _custom = custom;
        _profession = profession;
        _all = cards.LibraryCards();
        _picker = new HifCardPicker(_all, profession)
        {
            PreferredSectionTitle = "同计划已用",
            Allowed = card => _cards.CanAdd(Target, card),
            Preferred = card =>
                Targets.Any(item => Contains(card, item.Target))
                || Targets.Any(item => Contains(card, item.Target, Sibling(_profession()))),
            Describe = DescribeTile,
            Clicked = Toggle,
            Failure = () => _cards.Status,
            CountText = (visible, allowed) =>
            {
                var selected = _all.Where(_picker!.Allowed).Count(card => Contains(card, Target));
                return $"显示 {visible}/{allowed} 张 · 已选 {selected} 张（点击增删）";
            }
        };

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = 10 };
        var targetRow = new WrapPanel { Orientation = Orientation.Horizontal };
        targetRow.Children.Add(new TextBlock { Text = "点卡加入", VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 10, 6) });
        _target.Margin = new Thickness(0, 0, 14, 6);
        targetRow.Children.Add(_target);
        targetRow.Children.Add(new TextBlock
        {
            Text = Legend,
            Tag = "legend",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = Avalonia.Media.TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 0, 6)
        });
        root.Children.Add(targetRow);
        Grid.SetRow(_picker, 1);
        root.Children.Add(_picker);
        Content = root;

        _target.Select(0);
        _target.SelectionRequested += index => Open(Targets[index].Target);
        Refresh();
    }

    public void Open(HifLibraryTarget target)
    {
        Target = target;
        _target.Select(Array.FindIndex(Targets, item => item.Target == target));
        Refresh();
    }

    public void Refresh() => _picker.Refresh();

    private static string Sibling(string profession) => profession switch
    {
        "好调" => "集中",
        "集中" => "好调",
        "好印象" => "元気",
        "元気" => "好印象",
        "全力" => "強気",
        _ => "全力"
    };

    private bool Contains(HifLibraryCard card, HifLibraryTarget target, string? profession = null) =>
        _cards.InList(target, card.Id, profession) || target == HifLibraryTarget.Acquisition && _custom.InList(card.Id, profession);

    private HifCardPicker.TileState DescribeTile(HifLibraryCard card)
    {
        var inTarget = Contains(card, Target);
        var marks = new (bool On, string Badge, string Label)[]
        {
            (_cards.InList(HifLibraryTarget.Priority, card.Id), "出", "出牌优先级"),
            (_cards.InList(HifLibraryTarget.Acquisition, card.Id), "获", "优先获取"),
            (_custom.InList(card.Id), "定", "定制"),
            (_cards.InList(HifLibraryTarget.SwapOut, card.Id), "换", "授业换出卡")
        }.Where(mark => mark.On).ToList();
        var detail = HifCardPicker.CardDetail(card);
        if (marks.Count > 0) detail += "\n已在：" + string.Join("、", marks.Select(mark => mark.Label));
        if (Target == HifLibraryTarget.Acquisition && !inTarget)
            detail += _custom.Customizable(card.Id) ? "\n加入后默认关闭「优先获取」" : "\n无定制项，加入后仅用于优先获取";
        if (inTarget)
        {
            detail += Target == HifLibraryTarget.Acquisition && _custom.InList(card.Id)
                ? "\n点击同时移出获取与定制名单（会清空已设定制次数）"
                : "\n点击移出";
        }
        else
        {
            detail += "\n点击加入";
        }
        return new HifCardPicker.TileState(inTarget, false, string.Join(" ", marks.Select(mark => mark.Badge)), detail);
    }

    public bool Toggle(HifLibraryCard card)
    {
        var include = !Contains(card, Target);
        if (Target != HifLibraryTarget.Acquisition) return _cards.SetInList(Target, card.Id, include);
        if (include && _custom.Customizable(card.Id))
        {
            _custom.SetInList(card.Id, true);
            return true;
        }
        _custom.SetInList(card.Id, false);
        return _cards.SetInList(HifLibraryTarget.Acquisition, card.Id, include);
    }
}
