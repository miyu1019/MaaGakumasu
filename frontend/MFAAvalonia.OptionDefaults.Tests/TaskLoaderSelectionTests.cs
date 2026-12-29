using Avalonia;
using Avalonia.Controls;
using Avalonia.Headless;
using Avalonia.Media;
using Avalonia.Threading;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.LivePreview;
using MFAAvalonia.ViewModels.Other;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using MFAAvalonia.ViewModels.Windows;
using MFAAvalonia.Views.Pages;
using SukiUI.Dialogs;
using SukiUI.Toasts;
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.OptionDefaults.Tests;

[CollectionDefinition("TaskLoaderSelection", DisableParallelization = true)]
public class TaskLoaderSelectionCollection;

[Collection("TaskLoaderSelection")]
public sealed class TaskLoaderSelectionTests(OptionControlsTestSession fixture) : IClassFixture<OptionControlsTestSession>
{
    [Fact]
    public void RestoreEnableSetting_UpdatesFieldSilentlyWithoutTriggeringRequestSetOptionOrPropertyChanged()
    {
        var vm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
        var setOptionCalls = 0;
        vm.SetOptionRequested += (_, _) => setOptionCalls++;

        var item = CreateTaskRow("HIF本战", "ProduceHIF", vm);
        var propertyChangedCalls = 0;
        item.PropertyChanged += (_, _) => propertyChangedCalls++;

        item.RestoreEnableSetting(true);

        Assert.True(item.EnableSetting);
        Assert.Equal(0, setOptionCalls);
        Assert.Equal(0, propertyChangedCalls);

        item.RestoreEnableSetting(false);

        Assert.False(item.EnableSetting);
        Assert.Equal(0, setOptionCalls);
        Assert.Equal(0, propertyChangedCalls);
    }

    [Fact]
    public Task LoadTasks_FromWorkerThread_PreservesSelectedHifTaskWithoutCrossThreadSetOption() =>
        RunAsync(async () =>
        {
            using var env = new ReloadTestEnvironment();
            var oldClose = env.ViewModel.TaskItemViewModels[0];
            var oldStart = env.ViewModel.TaskItemViewModels[1];
            var oldHif = env.ViewModel.TaskItemViewModels[2];
            oldHif.RestoreEnableSetting(true);

            var events = new ConcurrentQueue<(DragItemViewModel Item, bool Value, bool OnUiThread)>();
            env.ViewModel.SetOptionRequested += (item, value) =>
                events.Enqueue((item, value, Dispatcher.UIThread.CheckAccess()));

            var loader = new TaskLoader(env.Catalogue, env.ViewModel);
            var firstTask = false;
            var snapshot = env.ViewModel.TaskItemViewModels.ToList();

            var loaded = await Task.Run(() => loader.LoadTasks(env.Catalogue.Task!, null, ref firstTask, snapshot));

            Assert.True(loaded);
            Assert.Equal(["关闭游戏", "启动游戏", "HIF本战"],
                env.ViewModel.TaskItemViewModels.Select(item => item.InterfaceItem?.Name));

            var newClose = env.ViewModel.TaskItemViewModels[0];
            var newStart = env.ViewModel.TaskItemViewModels[1];
            var newHif = env.ViewModel.TaskItemViewModels[2];

            Assert.NotSame(oldClose, newClose);
            Assert.NotSame(oldStart, newStart);
            Assert.NotSame(oldHif, newHif);
            Assert.False(newClose.EnableSetting);
            Assert.False(newStart.EnableSetting);
            Assert.True(newHif.EnableSetting);

            var recorded = events.ToArray();
            Assert.NotEmpty(recorded);
            Assert.All(recorded, e => Assert.True(e.OnUiThread));
            Assert.All(recorded, e => Assert.Same(newHif, e.Item));
            Assert.True(recorded[^1].Value);
        });

    [Fact]
    public Task LoadTasks_FromWorkerThread_PreservesResourceAndControllerOptionSelection() =>
        RunAsync(async () =>
        {
            using var env = new ReloadTestEnvironment(includeResourceOption: true, includeControllerOption: true);
            var resourceItem = env.ViewModel.TaskItemViewModels[0];
            var controllerItem = env.ViewModel.TaskItemViewModels[1];
            Assert.True(resourceItem.IsResourceOptionItem);
            Assert.True(controllerItem.IsResourceOptionItem);

            // 1. 选中资源设置项后重载
            resourceItem.RestoreEnableSetting(true);
            var events = new ConcurrentQueue<(DragItemViewModel Item, bool Value, bool OnUiThread)>();
            env.ViewModel.SetOptionRequested += (item, value) =>
                events.Enqueue((item, value, Dispatcher.UIThread.CheckAccess()));

            var loader = new TaskLoader(env.Catalogue, env.ViewModel);
            var firstTask = false;
            var snapshot = env.ViewModel.TaskItemViewModels.ToList();

            var loaded = await Task.Run(() => loader.LoadTasks(env.Catalogue.Task!, null, ref firstTask, snapshot));

            Assert.True(loaded);
            Assert.Same(resourceItem, env.ViewModel.TaskItemViewModels[0]);
            Assert.True(env.ViewModel.TaskItemViewModels[0].EnableSetting);
            Assert.False(env.ViewModel.TaskItemViewModels[1].EnableSetting);
            Assert.All(env.ViewModel.TaskItemViewModels.Skip(2), item => Assert.False(item.EnableSetting));
            Assert.All(events, e => Assert.True(e.OnUiThread));

            // 2. 切换选中控制器设置项后再次重载
            events.Clear();
            resourceItem.RestoreEnableSetting(false);
            controllerItem.RestoreEnableSetting(true);
            snapshot = env.ViewModel.TaskItemViewModels.ToList();

            loaded = await Task.Run(() => loader.LoadTasks(env.Catalogue.Task!, null, ref firstTask, snapshot));

            Assert.True(loaded);
            Assert.Same(controllerItem, env.ViewModel.TaskItemViewModels[1]);
            Assert.False(env.ViewModel.TaskItemViewModels[0].EnableSetting);
            Assert.True(env.ViewModel.TaskItemViewModels[1].EnableSetting);
            Assert.All(env.ViewModel.TaskItemViewModels.Skip(2), item => Assert.False(item.EnableSetting));
            Assert.All(events, e => Assert.True(e.OnUiThread));
        });

    [Fact]
    public Task TaskQueueView_ReloadWithSelectedHifTask_KeepsSelectionClearsOldItemAndAvoidsDuplicateRedraw() =>
        RunAsync(async () =>
        {
            using var env = new ReloadTestEnvironment();
            var view = env.CreateAttachedView();
            var listBox = view.FindControl<ListBox>("TaskListBox")!;
            var commonOptions = view.FindControl<StackPanel>("CommonOptionSettings")!;

            // 先选关闭游戏，再切到 HIF本战，验证旧项 EnableSetting 被静默清空
            listBox.SelectedItem = env.ViewModel.TaskItemViewModels[0];
            Dispatcher.UIThread.RunJobs();
            Assert.True(env.ViewModel.TaskItemViewModels[0].EnableSetting);

            var oldHif = env.ViewModel.TaskItemViewModels[2];
            listBox.SelectedItem = oldHif;
            Dispatcher.UIThread.RunJobs();
            Assert.False(env.ViewModel.TaskItemViewModels[0].EnableSetting);
            Assert.True(oldHif.EnableSetting);
            Assert.Same(oldHif, listBox.SelectedItem);

            var setOptionTrueCount = 0;
            var offUiThreadCalls = 0;
            env.ViewModel.SetOptionRequested += (_, value) =>
            {
                if (!Dispatcher.UIThread.CheckAccess()) Interlocked.Increment(ref offUiThreadCalls);
                if (value) Interlocked.Increment(ref setOptionTrueCount);
            };

            var loader = new TaskLoader(env.Catalogue, env.ViewModel);
            var firstTask = false;
            var snapshot = env.ViewModel.TaskItemViewModels.ToList();

            var loaded = await Task.Run(() => loader.LoadTasks(env.Catalogue.Task!, null, ref firstTask, snapshot));
            Dispatcher.UIThread.RunJobs();

            Assert.True(loaded);
            Assert.Equal(0, offUiThreadCalls);

            var newClose = env.ViewModel.TaskItemViewModels[0];
            var newStart = env.ViewModel.TaskItemViewModels[1];
            var newHif = env.ViewModel.TaskItemViewModels[2];

            Assert.Same(newHif, listBox.SelectedItem);
            Assert.False(newClose.EnableSetting);
            Assert.False(newStart.EnableSetting);
            Assert.True(newHif.EnableSetting);
            Assert.Equal(1, setOptionTrueCount);
            Assert.Contains(commonOptions.Children, child => child.IsVisible);
        });

    [Fact]
    public Task TaskQueueView_ReloadWithSelectedResourceOption_PreservesResourceSelection() =>
        RunAsync(async () =>
        {
            using var env = new ReloadTestEnvironment(includeResourceOption: true, includeControllerOption: false);
            var view = env.CreateAttachedView();
            var listBox = view.FindControl<ListBox>("TaskListBox")!;
            var resourceItem = env.ViewModel.TaskItemViewModels[0];

            listBox.SelectedItem = resourceItem;
            Dispatcher.UIThread.RunJobs();
            Assert.True(resourceItem.EnableSetting);
            Assert.Same(resourceItem, listBox.SelectedItem);

            var loader = new TaskLoader(env.Catalogue, env.ViewModel);
            var firstTask = false;
            var snapshot = env.ViewModel.TaskItemViewModels.ToList();

            var loaded = await Task.Run(() => loader.LoadTasks(env.Catalogue.Task!, null, ref firstTask, snapshot));
            Dispatcher.UIThread.RunJobs();

            Assert.True(loaded);
            Assert.Same(resourceItem, listBox.SelectedItem);
            Assert.True(resourceItem.EnableSetting);
            Assert.All(env.ViewModel.TaskItemViewModels.Skip(1), item => Assert.False(item.EnableSetting));
        });

    private Task RunAsync(Func<Task> action) => fixture.Session.Dispatch(async () =>
    {
        await action();
        return true;
    }, CancellationToken.None);

    private static DragItemViewModel CreateTaskRow(string name, string entry, TaskQueueViewModel owner,
        List<MaaInterface.MaaInterfaceSelectOption>? options = null)
    {
        var task = new MaaInterface.MaaInterfaceTask
        {
            Name = name,
            Entry = entry,
            Check = true,
            Option = options
        };
        var item = (DragItemViewModel)RuntimeHelpers.GetUninitializedObject(typeof(DragItemViewModel));
        typeof(DragItemViewModel).GetField("_interfaceItem", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, task);
        typeof(DragItemViewModel).GetField("_name", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, name);
        typeof(DragItemViewModel).GetField("_isInitialized", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, true);
        typeof(DragItemViewModel).GetField("_isCheckedWithNull", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, true);
        typeof(DragItemViewModel).GetField("_isResourceSupported", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, true);
        typeof(DragItemViewModel).GetField("_isControllerSupported", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, true);
        typeof(DragItemViewModel).GetField("_isTaskSupported", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, true);
        typeof(DragItemViewModel).GetField("_isDefinitionAvailable", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(item, true);
        item.OwnerViewModel = owner;
        return item;
    }

    private sealed class ReloadTestEnvironment : IDisposable
    {
        private readonly string _directory = Path.Combine(Path.GetTempPath(),
            "MFAATaskLoaderSelectionTests-" + Guid.NewGuid().ToString("N"));
        private readonly MaaInterface? _previousInterface;
        private readonly ConcurrentDictionary<Type, Lazy<object>> _serviceCache;
        private readonly Dictionary<Type, Lazy<object>?> _previousServices = new();
        private readonly Dictionary<object, (bool Existed, object? Value)> _previousResources = new();
        private Window? _window;

        public MaaInterface Catalogue { get; }
        public TaskQueueViewModel ViewModel { get; }

        public ReloadTestEnvironment(bool includeResourceOption = false, bool includeControllerOption = false)
        {
            Directory.CreateDirectory(_directory);
            var instancePath = Path.Combine(_directory, "instance.json");
            File.WriteAllText(instancePath, """
                {
                  "TaskItems": [
                    { "name": "关闭游戏", "entry": "CloseGame", "default_check": true },
                    { "name": "启动游戏", "entry": "StartGame", "default_check": true },
                    { "name": "HIF本战", "entry": "ProduceHIF", "default_check": true, "option": [ { "name": "HIF.模式", "index": 0, "selected_case": "默认" } ] }
                  ],
                  "CurrentTasks": [
                    "关闭游戏<|||>CloseGame",
                    "启动游戏<|||>StartGame",
                    "HIF本战<|||>ProduceHIF"
                  ],
                  "Resource": "官服"
                }
                """);

            _serviceCache = (ConcurrentDictionary<Type, Lazy<object>>)typeof(Instances)
                .GetField("ServiceCache", BindingFlags.Static | BindingFlags.NonPublic)!.GetValue(null)!;

            var root = (RootViewModel)RuntimeHelpers.GetUninitializedObject(typeof(RootViewModel));
            root.Idle = true;
            var guiSettings = (GuiSettingsUserControlModel)RuntimeHelpers.GetUninitializedObject(typeof(GuiSettingsUserControlModel));
            var versionSettings = (VersionUpdateSettingsUserControlModel)RuntimeHelpers.GetUninitializedObject(typeof(VersionUpdateSettingsUserControlModel));
            var tabBar = (InstanceTabBarViewModel)RuntimeHelpers.GetUninitializedObject(typeof(InstanceTabBarViewModel));
            typeof(InstanceTabBarViewModel).GetField("<Tabs>k__BackingField", BindingFlags.Instance | BindingFlags.NonPublic)
                ?.SetValue(tabBar, new ObservableCollection<InstanceTabViewModel>());

            InstallService(typeof(RootViewModel), root);
            InstallService(typeof(GuiSettingsUserControlModel), guiSettings);
            InstallService(typeof(ISukiDialogManager), new SukiDialogManager());
            InstallService(typeof(ISukiToastManager), new SukiToastManager());
            InstallService(typeof(VersionUpdateSettingsUserControlModel), versionSettings);
            InstallService(typeof(InstanceTabBarViewModel), tabBar);

            var modeOption = new MaaInterface.MaaInterfaceOption
            {
                Type = "select",
                Cases = [new MaaInterface.MaaInterfaceOptionCase { Name = "默认" }]
            };
            var resource = new MaaInterface.MaaInterfaceResource
            {
                Name = "官服",
                Path = ["resource/base"],
                Option = includeResourceOption ? ["资源选项"] : null,
                SelectOptions = includeResourceOption
                    ? [new MaaInterface.MaaInterfaceSelectOption { Name = "资源选项", SelectedCase = "默认", Index = 0 }]
                    : null
            };
            var controller = new MaaInterface.MaaResourceController
            {
                Name = "ADB",
                Type = "Adb",
                Option = includeControllerOption ? ["控制器选项"] : null,
                SelectOptions = includeControllerOption
                    ? [new MaaInterface.MaaInterfaceSelectOption { Name = "控制器选项", SelectedCase = "默认", Index = 0 }]
                    : null
            };

            Catalogue = new MaaInterface
            {
                Resource = [resource],
                Controller = [controller],
                Option = new Dictionary<string, MaaInterface.MaaInterfaceOption>
                {
                    ["HIF.模式"] = modeOption,
                    ["资源选项"] = modeOption,
                    ["控制器选项"] = modeOption
                },
                Task =
                [
                    new MaaInterface.MaaInterfaceTask { Name = "关闭游戏", Entry = "CloseGame", Check = true },
                    new MaaInterface.MaaInterfaceTask { Name = "启动游戏", Entry = "StartGame", Check = true },
                    new MaaInterface.MaaInterfaceTask
                    {
                        Name = "HIF本战",
                        Entry = "ProduceHIF",
                        Check = true,
                        Option = [new MaaInterface.MaaInterfaceSelectOption { Name = "HIF.模式", SelectedCase = "默认", Index = 0 }]
                    }
                ]
            };
            Catalogue.Resources["官服"] = resource;

            _previousInterface = MaaProcessor.Interface;
            SetStaticInterface(Catalogue);

            var config = (InstanceConfiguration)Activator.CreateInstance(typeof(InstanceConfiguration),
                BindingFlags.Instance | BindingFlags.NonPublic, null,
                ["test", instancePath, new MFAConfiguration("test", "unused-test-config", new())], null)!;

            var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
            typeof(MaaProcessor).GetField("<InstanceConfiguration>k__BackingField", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(processor, config);
            processor.TasksSource = [];

            ViewModel = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
            typeof(TaskQueueViewModel).GetField("_processorField", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, processor);
            typeof(TaskQueueViewModel).GetField("_currentResource", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, "官服");
            typeof(TaskQueueViewModel).GetField("_currentController", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, MaaControllerTypes.Adb);
            typeof(TaskQueueViewModel).GetField("_savedControllerName", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, "ADB");
            typeof(TaskQueueViewModel).GetField("_selectedController", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, controller);
            typeof(TaskQueueViewModel).GetField("_currentResources", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, new ObservableCollection<MaaInterface.MaaInterfaceResource> { resource });
            typeof(TaskQueueViewModel).GetField("_controllerOptions", BindingFlags.Instance | BindingFlags.NonPublic)!
                .SetValue(ViewModel, new ObservableCollection<MaaInterface.MaaResourceController> { controller });
            typeof(TaskQueueViewModel).GetField("<LiveFrames>k__BackingField", BindingFlags.Instance | BindingFlags.NonPublic)
                ?.SetValue(ViewModel, new LiveFrameStream());
            typeof(TaskQueueViewModel).GetField("_devices", BindingFlags.Instance | BindingFlags.NonPublic)
                ?.SetValue(ViewModel, new ObservableCollection<object>());
            typeof(TaskQueueViewModel).GetField("_logItemViewModels", BindingFlags.Instance | BindingFlags.NonPublic)
                ?.SetValue(ViewModel, new ObservableCollection<LogItemViewModel>());
            ViewModel.GlobalSelectOptions = [];
            ViewModel.SettingSectionOptions = new(StringComparer.Ordinal);
            ViewModel.IsTaskConfigurationValid = true;

            var initialItems = new ObservableCollection<DragItemViewModel>();
            if (includeResourceOption)
            {
                var resItem = new DragItemViewModel(resource) { OwnerViewModel = ViewModel, IsVisible = true };
                initialItems.Add(resItem);
            }
            if (includeControllerOption)
            {
                var syntheticController = new MaaInterface.MaaInterfaceResource
                {
                    Name = "__ControllerOption__ADB",
                    SelectOptions = controller.SelectOptions
                };
                var ctrlItem = new DragItemViewModel(syntheticController) { OwnerViewModel = ViewModel, IsVisible = true };
                initialItems.Add(ctrlItem);
            }
            initialItems.Add(CreateTaskRow("关闭游戏", "CloseGame", ViewModel));
            initialItems.Add(CreateTaskRow("启动游戏", "StartGame", ViewModel));
            initialItems.Add(CreateTaskRow("HIF本战", "ProduceHIF", ViewModel,
                [new MaaInterface.MaaInterfaceSelectOption { Name = "HIF.模式", SelectedCase = "默认", Index = 0 }]));

            using (ViewModel.SuppressTaskStateSaving())
                ViewModel.TaskItemViewModels = initialItems;
        }

        public TaskQueueView CreateAttachedView()
        {
            var appResources = Application.Current!.Resources;
            InstallResource(appResources, "MdXamlPlugin", new Markdown.Avalonia.MdAvPlugins());
            var dummyGeometry = Geometry.Parse("M0,0 L1,1");
            foreach (var key in new[]
                     {
                         "FullScreenGeometry",
                         "FullScreenReturnGeometry",
                         "LinkGeometry",
                         "RefreshGeometry",
                         "PlayGeometry",
                         "StopGeometry"
                     })
            {
                InstallResource(appResources, key, dummyGeometry);
            }

            var view = new TaskQueueView { DataContext = ViewModel };
            _window = new Window { Width = 1200, Height = 800, Content = view };
            _window.Show();
            _window.UpdateLayout();
            Dispatcher.UIThread.RunJobs();
            return view;
        }

        private void InstallResource(IResourceDictionary resources, object key, object value)
        {
            if (!_previousResources.ContainsKey(key))
            {
                var existed = resources.TryGetValue(key, out var previous);
                _previousResources[key] = (existed, previous);
            }
            resources[key] = value;
        }

        private void InstallService(Type type, object instance)
        {
            _serviceCache.TryGetValue(type, out var previous);
            _previousServices[type] = previous;
            _serviceCache[type] = new Lazy<object>(() => instance);
        }

        private static void SetStaticInterface(MaaInterface? value)
        {
            var backingField = typeof(MaaProcessor).GetField("<Interface>k__BackingField", BindingFlags.Static | BindingFlags.NonPublic);
            if (backingField != null)
            {
                backingField.SetValue(null, value);
                return;
            }
            typeof(MaaProcessor).GetProperty(nameof(MaaProcessor.Interface), BindingFlags.Public | BindingFlags.Static)!
                .SetValue(null, value);
        }

        public void Dispose()
        {
            _window?.Close();
            if (Application.Current is { Resources: { } appResources })
            {
                foreach (var (key, (existed, previous)) in _previousResources)
                {
                    if (existed) appResources[key] = previous;
                    else appResources.Remove(key);
                }
            }
            SetStaticInterface(_previousInterface);
            foreach (var (type, previous) in _previousServices)
            {
                if (previous == null) _serviceCache.TryRemove(type, out _);
                else _serviceCache[type] = previous;
            }
            var resolved = Path.GetFullPath(_directory);
            if (resolved.StartsWith(Path.GetFullPath(Path.GetTempPath()), StringComparison.OrdinalIgnoreCase)
                && Directory.Exists(resolved))
            {
                Directory.Delete(resolved, recursive: true);
            }
        }
    }
}
