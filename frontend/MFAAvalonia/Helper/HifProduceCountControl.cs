using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.Windows;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Helper;

public static class HifProduceCountControl
{
    public const string Tag = "hif-produce-count";
    public const string StepperName = "HifProduceCountStepper";
    public const string InfiniteToggleName = "HifProduceCountInfiniteToggle";
    public const string RuntimeBadgeName = "HifProduceCountRuntimeBadge";
    public const string RuntimeBadgeTextName = "HifProduceCountRuntimeBadgeText";

    public static bool IsHifTask(DragItemViewModel? item) =>
        string.Equals(item?.InterfaceItem?.Entry, HifProduceCountLogic.TaskEntry, StringComparison.Ordinal);

    public static (bool IsInfinite, int TargetCount, string RawValue) ParseCountSpec(DragItemViewModel? item)
    {
        var options = item?.InterfaceItem?.Option;
        if (options == null || options.Count == 0)
            return HifProduceCountLogic.ParseRawCountSpec(null).ToTuple();

        var countOption = options.FirstOrDefault(o =>
            string.Equals(o.Name, HifProduceCountLogic.OptionName, StringComparison.Ordinal));
        var rawData = countOption?.Data != null
            && countOption.Data.TryGetValue(HifProduceCountLogic.FieldName, out var stored)
            ? stored
            : null;
        var manualRaw = FindLegacyManualProduceTimes(options, countOption);

        return HifProduceCountLogic.ParseRawCountSpec(
            rawDataValue: rawData,
            legacyIndex: countOption?.Index,
            legacySelectedCase: countOption?.SelectedCase,
            legacyManualValue: manualRaw).ToTuple();
    }

    public static bool TryApplyCountOverride(DragItemViewModel? item, Dictionary<string, JToken> overrides)
    {
        ArgumentNullException.ThrowIfNull(overrides);
        if (!IsHifTask(item))
            return false;

        var (isInfinite, targetCount, rawValue) = ParseCountSpec(item);
        HifProduceCountLogic.ApplyCountOverride(new HifProduceCountSpec(isInfinite, targetCount, rawValue), overrides);
        return true;
    }

    public static bool WriteCountValue(DragItemViewModel? item, int count) =>
        WriteCountValue(item, count, saveConfigurationAction: null);

    internal static bool WriteCountValue(DragItemViewModel? item, int count, Action? saveConfigurationAction)
    {
        var clamped = Math.Clamp(count, HifProduceCountLogic.MinCount, HifProduceCountLogic.MaxCount);
        return WriteRawValue(item, clamped.ToString(CultureInfo.InvariantCulture), saveConfigurationAction);
    }

    public static bool WriteInfinite(DragItemViewModel? item) =>
        WriteInfinite(item, saveConfigurationAction: null);

    internal static bool WriteInfinite(DragItemViewModel? item, Action? saveConfigurationAction) =>
        WriteRawValue(item, HifProduceCountLogic.InfiniteValue, saveConfigurationAction);

    private static bool WriteRawValue(DragItemViewModel? item, string value, Action? saveConfigurationAction)
    {
        var task = item?.InterfaceItem;
        if (task == null)
            return false;

        task.Option ??= [];
        var option = task.Option.FirstOrDefault(o =>
            string.Equals(o.Name, HifProduceCountLogic.OptionName, StringComparison.Ordinal));
        if (option == null)
        {
            option = new MaaInterface.MaaInterfaceSelectOption { Name = HifProduceCountLogic.OptionName };
            task.Option.Add(option);
        }

        option.Index = null;
        option.SelectedCase = null;
        option.SelectionError = null;
        option.PipelineOverride = "{}";
        if (option.SubOptions != null)
        {
            option.SubOptions.RemoveAll(sub =>
                string.Equals(sub.Name, HifProduceCountLogic.LegacyManualOptionName, StringComparison.Ordinal));
            if (option.SubOptions.Count == 0)
                option.SubOptions = null;
        }
        task.Option.RemoveAll(opt =>
            string.Equals(opt.Name, HifProduceCountLogic.LegacyManualOptionName, StringComparison.Ordinal));

        (option.Data ??= new Dictionary<string, string?>())[HifProduceCountLogic.FieldName] = value;

        if (saveConfigurationAction != null)
            saveConfigurationAction();
        else
            item!.OwnerViewModel?.TrySaveTaskItems();

        item!.NotifyHifProduceCountChanged();
        return true;
    }

    private static string? FindLegacyManualProduceTimes(
        List<MaaInterface.MaaInterfaceSelectOption> options,
        MaaInterface.MaaInterfaceSelectOption? countOption)
    {
        if (countOption?.SubOptions != null)
        {
            var sub = countOption.SubOptions.FirstOrDefault(o =>
                string.Equals(o.Name, HifProduceCountLogic.LegacyManualOptionName, StringComparison.Ordinal));
            if (sub?.Data != null && sub.Data.TryGetValue(HifProduceCountLogic.FieldName, out var subVal)
                && !string.IsNullOrWhiteSpace(subVal))
                return subVal;
        }

        var sibling = options.FirstOrDefault(o =>
            string.Equals(o.Name, HifProduceCountLogic.LegacyManualOptionName, StringComparison.Ordinal));
        if (sibling?.Data != null && sibling.Data.TryGetValue(HifProduceCountLogic.FieldName, out var siblingVal)
            && !string.IsNullOrWhiteSpace(siblingVal))
            return siblingVal;

        return null;
    }

    public static Control Create(
        DragItemViewModel source,
        MaaInterface.MaaInterfaceSelectOption option,
        MaaInterface.MaaInterfaceOption interfaceOption,
        Grid labelPanel,
        TaskQueueViewModel viewModel,
        Action saveConfigurationAction,
        Func<bool> canEditOptions)
    {
        ArgumentNullException.ThrowIfNull(source);
        ArgumentNullException.ThrowIfNull(option);
        ArgumentNullException.ThrowIfNull(interfaceOption);
        ArgumentNullException.ThrowIfNull(labelPanel);
        ArgumentNullException.ThrowIfNull(viewModel);
        ArgumentNullException.ThrowIfNull(saveConfigurationAction);
        ArgumentNullException.ThrowIfNull(canEditOptions);

        var initialSpec = ParseCountSpec(source);
        var lastFiniteCount = initialSpec.IsInfinite
            ? HifProduceCountLogic.DefaultCount
            : initialSpec.TargetCount;
        var suppressEvents = false;

        var stepper = new NumericUpDown
        {
            Name = StepperName,
            Minimum = HifProduceCountLogic.MinCount,
            Maximum = HifProduceCountLogic.MaxCount,
            Increment = 1,
            FormatString = "0",
            ParsingNumberStyle = NumberStyles.Integer,
            ClipValueToMinMax = true,
            AllowSpin = true,
            ShowButtonSpinner = true,
            MinWidth = 76,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            VerticalAlignment = VerticalAlignment.Center,
            Classes = { "TaskOptionLikeCombo" }
        };
        AutomationProperties.SetAutomationId(stepper, StepperName);
        AutomationProperties.SetName(stepper, "培育次数");
        ToolTip.SetTip(stepper, "设置本次培育局数（1～999，支持 ± / 直输 / 滚轮）；运行期间同步递减显示剩余局数");

        var infiniteToggle = new ToggleButton
        {
            Name = InfiniteToggleName,
            Content = HifProduceCountLogic.InfiniteValue,
            FontSize = 15,
            FontWeight = FontWeight.SemiBold,
            MinWidth = 38,
            Height = 38,
            MinHeight = 38,
            Padding = new Thickness(10, 0),
            CornerRadius = new CornerRadius(8),
            HorizontalContentAlignment = HorizontalAlignment.Center,
            VerticalContentAlignment = VerticalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center
        };
        AutomationProperties.SetAutomationId(infiniteToggle, InfiniteToggleName);
        AutomationProperties.SetName(infiniteToggle, "无限循环");
        ToolTip.SetTip(infiniteToggle, "点击开启/关闭无限循环；开启后禁用步进器，再次点击切回原有限局数");

        var runtimeBadgeText = new TextBlock
        {
            Name = RuntimeBadgeTextName,
            FontSize = 11.5,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
            TextWrapping = TextWrapping.NoWrap
        };
        runtimeBadgeText.Bind(TextBlock.ForegroundProperty, new DynamicResourceExtension("SukiPrimaryColor"));

        var runtimeBadge = new Border
        {
            Name = RuntimeBadgeName,
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(7, 3),
            VerticalAlignment = VerticalAlignment.Center,
            IsVisible = false,
            Child = runtimeBadgeText
        };
        runtimeBadge.Bind(Border.BackgroundProperty, new DynamicResourceExtension("SukiPrimaryColor15"));

        var editorPanel = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"),
            ColumnSpacing = 6,
            MinWidth = 176,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            VerticalAlignment = VerticalAlignment.Center
        };
        Grid.SetColumn(stepper, 0);
        Grid.SetColumn(infiniteToggle, 1);
        Grid.SetColumn(runtimeBadge, 2);
        editorPanel.Children.Add(stepper);
        editorPanel.Children.Add(infiniteToggle);
        editorPanel.Children.Add(runtimeBadge);

        var grid = new Grid
        {
            ColumnDefinitions =
            {
                new ColumnDefinition { Width = new GridLength(5, GridUnitType.Star) },
                new ColumnDefinition { Width = new GridLength(6, GridUnitType.Star) }
            },
            Margin = new Thickness(12, 6),
            Tag = Tag
        };
        Grid.SetColumn(labelPanel, 0);
        Grid.SetColumn(editorPanel, 1);
        grid.Children.Add(labelPanel);
        grid.Children.Add(editorPanel);
        TaskOptionGenerator.ApplyResponsiveBehavior(grid, labelPanel, editorPanel);

        bool SafeCanEdit()
        {
            try
            {
                return canEditOptions();
            }
            catch (InvalidOperationException)
            {
                return viewModel.Idle;
            }
        }

        void SyncFromState()
        {
            var (isInfinite, targetCount, rawValue) = ParseCountSpec(source);
            var configured = new HifProduceCountSpec(isInfinite, targetCount, rawValue);
            if (!configured.IsInfinite)
                lastFiniteCount = configured.TargetCount;

            var state = HifProduceCountLogic.ComputeViewState(
                configuredSpec: configured,
                lastFiniteCount: lastFiniteCount,
                canEdit: SafeCanEdit(),
                isRunRunning: source.IsRunRunning,
                isHifCountTracking: source.IsHifCountTracking,
                isInfiniteRun: source.IsInfiniteRun,
                completedRunCount: source.CompletedRunCount,
                totalRunCount: source.TotalRunCount);

            suppressEvents = true;
            try
            {
                // 放宽边界时先改 Minimum/Maximum 再赋 Value，收紧时相反，避免被旧边界夹紧
                if (state.Minimum < stepper.Minimum)
                    stepper.Minimum = state.Minimum;
                if (state.Maximum > stepper.Maximum)
                    stepper.Maximum = state.Maximum;

                stepper.Value = state.StepperValue;
                stepper.Minimum = state.Minimum;
                stepper.Maximum = state.Maximum;
                stepper.IsEnabled = state.IsStepperEnabled;

                infiniteToggle.IsChecked = state.IsInfiniteChecked;
                infiniteToggle.IsEnabled = state.IsInfiniteButtonEnabled;

                runtimeBadge.IsVisible = state.ShowRuntimeBadge;
                runtimeBadgeText.Text = state.RuntimeBadgeText;
                ToolTip.SetTip(runtimeBadge, string.IsNullOrWhiteSpace(state.RuntimeBadgeToolTip)
                    ? null
                    : state.RuntimeBadgeToolTip);
            }
            finally
            {
                suppressEvents = false;
            }
        }

        void SyncOnUiThread()
        {
            if (Avalonia.Threading.Dispatcher.UIThread.CheckAccess())
                SyncFromState();
            else
                DispatcherHelper.PostOnMainThread(SyncFromState);
        }

        stepper.ValueChanged += (_, _) =>
        {
            if (suppressEvents)
                return;
            if (!SafeCanEdit() || source.IsRunRunning)
            {
                SyncFromState();
                return;
            }
            if (stepper.Value is not { } decimalValue)
                return;

            var clamped = Math.Clamp((int)Math.Round(decimalValue), HifProduceCountLogic.MinCount, HifProduceCountLogic.MaxCount);
            if (decimalValue != clamped)
            {
                suppressEvents = true;
                try { stepper.Value = clamped; }
                finally { suppressEvents = false; }
            }

            lastFiniteCount = clamped;
            WriteCountValue(source, clamped, saveConfigurationAction);
            SyncFromState();
        };

        stepper.LostFocus += (_, _) =>
        {
            if (!suppressEvents && stepper.Value == null)
                SyncFromState();
        };

        infiniteToggle.IsCheckedChanged += (_, _) =>
        {
            if (suppressEvents)
                return;
            if (!SafeCanEdit() || source.IsRunRunning)
            {
                SyncFromState();
                return;
            }

            if (infiniteToggle.IsChecked == true)
            {
                WriteInfinite(source, saveConfigurationAction);
            }
            else
            {
                var restore = Math.Clamp(lastFiniteCount, HifProduceCountLogic.MinCount, HifProduceCountLogic.MaxCount);
                WriteCountValue(source, restore, saveConfigurationAction);
            }
            SyncFromState();
        };

        void OnSourcePropertyChanged(object? _, PropertyChangedEventArgs e)
        {
            if (string.IsNullOrEmpty(e.PropertyName)
                || e.PropertyName is nameof(DragItemViewModel.RunState)
                    or nameof(DragItemViewModel.IsRunRunning)
                    or nameof(DragItemViewModel.IsHifCountTracking)
                    or nameof(DragItemViewModel.IsInfiniteRun)
                    or nameof(DragItemViewModel.CompletedRunCount)
                    or nameof(DragItemViewModel.TotalRunCount)
                    or nameof(DragItemViewModel.RemainingRunCount)
                    or nameof(DragItemViewModel.IterationLabel))
            {
                SyncOnUiThread();
            }
        }

        void OnIdlePropertyChanged(object? _, PropertyChangedEventArgs e)
        {
            if (string.IsNullOrEmpty(e.PropertyName)
                || e.PropertyName is nameof(TaskQueueViewModel.Idle) or nameof(TaskQueueViewModel.IsRunning))
            {
                SyncOnUiThread();
            }
        }

        RootViewModel? subscribedRoot = null;
        var subscribed = false;

        void Subscribe()
        {
            if (subscribed)
                return;
            subscribed = true;
            source.PropertyChanged += OnSourcePropertyChanged;
            viewModel.PropertyChanged += OnIdlePropertyChanged;
            if (Instances.TryGetResolved<RootViewModel>(out var rootVm))
            {
                subscribedRoot = rootVm;
                subscribedRoot.PropertyChanged += OnIdlePropertyChanged;
            }
        }

        void Unsubscribe()
        {
            if (!subscribed)
                return;
            subscribed = false;
            source.PropertyChanged -= OnSourcePropertyChanged;
            viewModel.PropertyChanged -= OnIdlePropertyChanged;
            if (subscribedRoot != null)
            {
                subscribedRoot.PropertyChanged -= OnIdlePropertyChanged;
                subscribedRoot = null;
            }
        }

        grid.AttachedToVisualTree += (_, _) =>
        {
            Subscribe();
            SyncFromState();
        };
        grid.DetachedFromVisualTree += (_, _) => Unsubscribe();

        Subscribe();
        SyncFromState();
        return grid;
    }
}
