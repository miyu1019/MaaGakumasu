using System.Reflection;
using Avalonia.Threading;
using MaaFramework.Binding;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.LivePreview;
using MFAAvalonia.ViewModels.Pages;

static class LiveViewOffQa
{
    delegate bool SubmitFrameDelegate(ReadOnlySpan<byte> pixels, int width, int height, int channels, int generation);

    static FieldInfo Field(object value, string name) => value.GetType().GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!;
    static object? Invoke(object value, string name, params object?[] args) =>
        value.GetType().GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic)!.Invoke(value, args);
    static void Check(bool condition, string message) { if (!condition) throw new Exception(message); }
    static void Pump(Task task)
    {
        var deadline = DateTime.UtcNow.AddSeconds(10);
        while (!task.IsCompleted)
        {
            Dispatcher.UIThread.RunJobs();
            if (DateTime.UtcNow > deadline) throw new Exception("UI test timed out");
            Thread.Sleep(1);
        }
        task.GetAwaiter().GetResult();
    }

    public static void Run()
    {
        ConfigurationManager.SetLiveViewEnabled(false);
        using var vm = new TaskQueueViewModel("live-view-off-qa");
        var processor = vm.Processor;
        var scheduler = Field(vm, "_liveViewScheduler").GetValue(vm)!;
        var timer = (System.Timers.Timer)Field(scheduler, "_timer").GetValue(scheduler)!;
        var screenshots = Field(processor, "_screenshots").GetValue(processor)!;
        var startScreenshot = screenshots.GetType().GetMethod("Start")!;
        var addFrameAvailable = typeof(LiveFrameStream).GetMethod("add_FrameAvailable", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var removeFrameAvailable = typeof(LiveFrameStream).GetMethod("remove_FrameAvailable", BindingFlags.Instance | BindingFlags.NonPublic)!;
        Action consumer = () => { };

        using var resource = new MaaResource();
        var main = new MaaTasker { Resource = resource, Controller = MaaController.Null, DisposeOptions = (DisposeOptions)0 };
        processor.SetTasker(main);
        try
        {
            Pump((Task)Invoke(processor, "PrewarmScreenshotTaskerAsync", CancellationToken.None)!);
            Check(Invoke(processor, "AcquireScreenshot", false, false) == null, "Disabled preview acquired a tasker");
            Check(processor.PostScreencap() == MaaJobStatus.Invalid, "Disabled preview captured a frame");
            addFrameAvailable.Invoke(vm.LiveFrames, [consumer]);
            Check(!timer.Enabled, "Consumer attachment restarted disabled preview timer");

            vm.EnableLiveView = true;
            Check(timer.Enabled, "Enabling preview did not start its timer");

            var pending = new TaskCompletionSource<MaaTasker?>();
            Func<CancellationToken, Task<MaaTasker?>> factory = _ => pending.Task;
            startScreenshot.Invoke(screenshots, [factory, CancellationToken.None]);
            vm.EnableLiveView = false;
            Check(!timer.Enabled && vm.LiveViewImage == null, "Disabling preview did not stop/clear it");
            Check(processor.ScreenshotTasker == null, "Preview connection was retained");
            Check(ReferenceEquals(processor.MaaTasker, main), "Disabling preview replaced the main controller");

            // Late initialization completion must be retired, not published into a re-enabled cycle.
            var latePreview = new MaaTasker { Resource = resource, Controller = MaaController.Null, DisposeOptions = (DisposeOptions)0 };
            pending.SetResult(latePreview);
            var retirement = (Task)Field(screenshots, "_retirement").GetValue(screenshots)!;
            Pump(retirement);
            vm.EnableLiveView = true;
            Check(processor.ScreenshotTasker == null, "Old initialization survived a disable/enable cycle");

            vm.EnableLiveView = false;
            Check(!ConfigurationManager.GetLiveViewEnabled(), "Disabled setting was not saved globally");

            // A frame presented while disabled must not revive LiveViewImage or recurse infinitely.
            var submitMethod = typeof(LiveFrameStream).GetMethod("Submit", BindingFlags.Instance | BindingFlags.NonPublic)!;
            var presentMethod = typeof(LiveFrameStream).GetMethod("Present", BindingFlags.Instance | BindingFlags.NonPublic)!;
            var generationProp = typeof(LiveFrameStream).GetProperty("Generation", BindingFlags.Instance | BindingFlags.NonPublic)!;
            var submitFrame = (SubmitFrameDelegate)Delegate.CreateDelegate(typeof(SubmitFrameDelegate), vm.LiveFrames, submitMethod);
            var pixels = new byte[16 * 16 * 3];
            var gen = (int)generationProp.GetValue(vm.LiveFrames)!;
            submitFrame(pixels, 16, 16, 3, gen);
            presentMethod.Invoke(vm.LiveFrames, null);
            Dispatcher.UIThread.RunJobs();
            Check(vm.LiveViewImage == null, "Late frame revived disabled preview");
            Console.WriteLine("Live view off: no prewarm/capture; preview detached; main retained; timer/config/race checks passed.");
        }
        finally
        {
            removeFrameAvailable.Invoke(vm.LiveFrames, [consumer]);
            processor.SetTasker();
        }
    }
}
