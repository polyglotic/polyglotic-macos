using System.Diagnostics;
using System.Reflection;
using System.Xml;
using System.Xml.Linq;

internal static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        var assembly = Assembly.GetExecutingAssembly();
        bool interactive = args.Length == 0;
        try
        {
            if (interactive)
            {
                string id = assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
                    .Single(a => a.Key == "InstallerId").Value!;
                string local = Environment.GetFolderPath(
                    Environment.SpecialFolder.LocalApplicationData);
                string? standard = local.Length == 0 ? null : NormalizeFolder(Path.Combine(local, id));
                if (standard == null)
                {
                    Dialog.Invalid();
                    return 2;
                }
                string? choice = Dialog.Choose(standard);
                if (choice == null)
                    return 0;
                string? folder = NormalizeFolder(choice);
                if (folder == null || !CanInstall(folder, id))
                {
                    Dialog.Invalid();
                    return 2;
                }
                if (!folder.Equals(standard, StringComparison.OrdinalIgnoreCase))
                    args = ["--installto", folder];
            }
            return RunSetup(assembly, args);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException
            or System.ComponentModel.Win32Exception)
        {
            if (interactive)
                Dialog.Failed();
            return 1;
        }
    }

    static string? NormalizeFolder(string choice)
    {
        try
        {
            return Path.TrimEndingDirectorySeparator(Path.GetFullPath(choice));
        }
        catch (Exception e) when (e is ArgumentException or NotSupportedException
            or PathTooLongException)
        {
            return null;
        }
    }

    static bool CanInstall(string folder, string id)
    {
        try
        {
            if (Directory.GetParent(folder) == null)
                return false;
            Directory.CreateDirectory(folder);
            if (Directory.EnumerateFileSystemEntries(folder).Any())
            {
                var manifest = XElement.Load(Path.Combine(folder, "current", "sq.version"));
                var ns = manifest.Name.Namespace;
                if (manifest.Name != ns + "package" ||
                    manifest.Element(ns + "metadata")?.Element(ns + "id")?.Value != id)
                    return false;
            }
            using var probe = new FileStream(Path.Combine(folder, Path.GetRandomFileName()),
                FileMode.CreateNew, FileAccess.Write, FileShare.None, 1, FileOptions.DeleteOnClose);
            return true;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or XmlException)
        {
            return false;
        }
    }

    static int RunSetup(Assembly assembly, string[] args)
    {
        var directory = Directory.CreateTempSubdirectory();
        string setup = Path.Combine(directory.FullName, "Setup.exe");
        try
        {
            using (var resource = assembly.GetManifestResourceStream("Setup.exe")!)
            using (var output = new FileStream(setup, FileMode.CreateNew))
                resource.CopyTo(output);
            if (!OperatingSystem.IsWindows())
                File.SetUnixFileMode(setup, UnixFileMode.UserRead | UnixFileMode.UserExecute);
            var start = new ProcessStartInfo(setup) { UseShellExecute = false };
            foreach (string arg in args)
                start.ArgumentList.Add(arg);
            using var process = Process.Start(start)!;
            process.WaitForExit();
            return process.ExitCode;
        }
        finally
        {
            try
            {
                File.Delete(setup);
                directory.Delete();
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }
}
