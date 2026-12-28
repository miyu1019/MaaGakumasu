using Avalonia.Controls;
using Avalonia.Threading;
using Avalonia.VisualTree;
using MFAAvalonia.Views.UserControls;
using System.Linq;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.OptionDefaults.Tests;

public partial class OptionControlsTests
{
    [Fact]
    public Task OptionDescriptionsUseTooltipOnlyAndKeepSingleRowAlignment() => Run(() =>
    {
        using var context = new OptionControlsTestContext();
        var longDescription = string.Concat(Enumerable.Repeat("Description with many words. ", 15)).Trim();
        var panel = context.Generator.CreateInputControl(new() { Name = "example" }, new()
        {
            Name = "example", Type = "input",
            Inputs = [new() { Name = "alias", Label = "Alias", Default = "Example", Description = longDescription }]
        });
        panel.Width = 540;
        context.Show(panel);
        var row = Assert.IsType<Grid>(panel.GetVisualDescendants().OfType<TextBox>().Single().Parent!.Parent);
        var title = Assert.IsType<Grid>(row.Children.Single(c => Grid.GetColumn(c) == 0));
        var editor = row.Children.Single(c => Grid.GetColumn(c) == 1);
        var help = title.Children.OfType<TooltipBlock>().Single();
        Assert.True(help.IsVisible);
        Assert.Equal(longDescription, help.TooltipText);
        // No inline description TextBlock and no expand/collapse button.
        Assert.Single(title.Children.OfType<TextBlock>());
        Assert.DoesNotContain(row.GetVisualDescendants().OfType<Button>(), b => b.Content is string);
        foreach (var width in new[] { 540, 240, 540 })
        {
            panel.Width = width;
            Dispatcher.UIThread.RunJobs();
            if (width == 540)
                Assert.InRange(System.Math.Abs(title.Bounds.Center.Y - editor.Bounds.Center.Y), 0, 1);
            else
                Assert.True(editor.Bounds.Top >= title.Bounds.Bottom);
        }
        Assert.Equal(0, context.Saves);
    });

    [Fact]
    public Task DescriptionRoutesPlainAndRichContentToTooltipAndHidesWhenEmpty() => Run(() =>
    {
        using var context = new OptionControlsTestContext();
        var definition = SelectDefinition("select", "A");
        definition.Description = "Short plain hint";
        var panel = CreateSelectionControl(context, new() { Name = "choice" }, definition);
        context.Show(panel);
        var help = panel.GetVisualDescendants().OfType<TooltipBlock>().First(t => t.TooltipText == definition.Description);
        Assert.True(help.IsVisible);
        Assert.DoesNotContain(panel.GetVisualDescendants().OfType<TextBlock>(), t => t.Text == definition.Description);
        Assert.DoesNotContain(panel.GetVisualDescendants().OfType<Button>(), b => b.Content is string);

        help.TooltipText = "Summary\n**Full note**";
        Dispatcher.UIThread.RunJobs();
        Assert.True(help.IsVisible);
        Assert.Equal("Summary\n**Full note**", help.TooltipText);

        help.TooltipText = "![image](preview.png)";
        Dispatcher.UIThread.RunJobs();
        Assert.True(help.IsVisible);

        help.TooltipText = "  ";
        Dispatcher.UIThread.RunJobs();
        Assert.False(help.IsVisible);
        Assert.Equal(0, context.Saves);
    });
}
