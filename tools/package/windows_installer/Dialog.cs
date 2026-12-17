using System.Globalization;
using System.Reflection;

internal static class Dialog
{
    static readonly string Title = Assembly.GetExecutingAssembly()
        .GetCustomAttribute<AssemblyTitleAttribute>()!.Title;
    static readonly string[] Text = Messages();

    static string[] Messages()
    {
        using var reader = new StreamReader(
            Assembly.GetExecutingAssembly().GetManifestResourceStream("Messages.txt")!);
        var rows = reader.ReadToEnd().Trim().Split('\n')
            .Select(line => line.Trim().Split('|')).ToDictionary(row => row[0]);
        var culture = CultureInfo.CurrentUICulture;
        return rows.GetValueOrDefault(culture.Name)
            ?? rows.GetValueOrDefault(culture.TwoLetterISOLanguageName) ?? rows["en"];
    }

    public static string? Choose(string standard)
    {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        var install = new TaskDialogCommandLinkButton(Text[1], standard);
        var browse = new TaskDialogCommandLinkButton(Text[2]);
        var answer = TaskDialog.ShowDialog(new TaskDialogPage
        {
            Caption = Title,
            Heading = Title,
            Buttons = { install, browse, TaskDialogButton.Cancel },
            DefaultButton = install,
            AllowCancel = true
        });
        if (answer == install)
            return standard;
        if (answer != browse)
            return null;
        using var picker = new FolderBrowserDialog
        {
            Description = Title,
            UseDescriptionForTitle = true,
            InitialDirectory = Path.GetDirectoryName(standard) ?? ""
        };
        return picker.ShowDialog() == DialogResult.OK ? picker.SelectedPath : null;
    }

    public static void Invalid() =>
        MessageBox.Show(Text[3], Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);

    public static void Failed() =>
        MessageBox.Show(Text[4], Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
}
