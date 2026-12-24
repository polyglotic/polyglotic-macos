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

    sealed class InstallCard : Form
    {
        protected override bool ProcessDialogKey(Keys keyData)
        {
            if (keyData != Keys.Escape)
                return base.ProcessDialogKey(keyData);
            DialogResult = DialogResult.Cancel;
            return true;
        }
    }

    static DialogResult ShowCard(string standard)
    {
        using var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("Setup.ico");
        using var icon = stream == null ? null : new Icon(stream, 64, 64);
        using var logo = icon?.ToBitmap();
        using var card = new InstallCard
        {
            Text = Title,
            Icon = icon,
            ShowIcon = icon != null,
            FormBorderStyle = FormBorderStyle.FixedDialog,
            MaximizeBox = false,
            MinimizeBox = false,
            StartPosition = FormStartPosition.CenterScreen,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink
        };
        card.SuspendLayout();
        using var heading = new Font(card.Font.FontFamily,
            card.Font.SizeInPoints * 1.5f, FontStyle.Bold);
        using var bold = new Font(card.Font, FontStyle.Bold);
        var layout = new TableLayoutPanel
        {
            ColumnCount = 2,
            RowCount = 4,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            Padding = new Padding(24),
            Margin = Padding.Empty
        };
        layout.SuspendLayout();
        card.Controls.Add(layout);
        if (logo != null)
            layout.Controls.Add(new PictureBox
            {
                Image = logo,
                SizeMode = PictureBoxSizeMode.Zoom,
                Size = new Size(44, 44),
                Margin = new Padding(0, 0, 12, 0),
                TabStop = false
            }, 0, 0);
        layout.Controls.Add(new Label
        {
            Text = Title,
            UseMnemonic = false,
            Font = heading,
            AutoSize = true,
            Anchor = AnchorStyles.Left,
            Margin = Padding.Empty
        }, 1, 0);
        var folder = new TextBox
        {
            Text = standard,
            AccessibleName = standard,
            ReadOnly = true,
            Multiline = true,
            WordWrap = true,
            ScrollBars = ScrollBars.Vertical,
            BackColor = SystemColors.Window,
            ForeColor = SystemColors.WindowText,
            AutoSize = false,
            Size = new Size(360, 68),
            Anchor = AnchorStyles.Left | AnchorStyles.Right,
            Margin = new Padding(0, 16, 0, 16),
            TabIndex = 2
        };
        var install = new Button
        {
            Text = Text[1],
            AccessibleName = Text[1],
            AccessibleDescription = standard,
            Font = bold,
            AutoSize = true,
            Dock = DockStyle.Fill,
            Padding = new Padding(12, 8, 12, 8),
            Margin = Padding.Empty,
            BackColor = SystemColors.Highlight,
            ForeColor = SystemColors.HighlightText,
            FlatStyle = SystemInformation.HighContrast ? FlatStyle.System : FlatStyle.Flat,
            DialogResult = DialogResult.OK,
            TabIndex = 0
        };
        var browse = new Button
        {
            Text = Text[2],
            AccessibleName = Text[2],
            AutoSize = true,
            Anchor = AnchorStyles.None,
            Padding = new Padding(10, 4, 10, 4),
            Margin = new Padding(0, 10, 0, 0),
            UseVisualStyleBackColor = true,
            DialogResult = DialogResult.Continue,
            TabIndex = 1
        };
        layout.Controls.Add(folder, 0, 1);
        layout.Controls.Add(install, 0, 2);
        layout.Controls.Add(browse, 0, 3);
        foreach (var control in new Control[] { folder, install, browse })
            layout.SetColumnSpan(control, 2);
        card.AcceptButton = install;
        card.ActiveControl = install;
        card.AutoScaleDimensions = new SizeF(96, 96);
        card.AutoScaleMode = AutoScaleMode.Dpi;
        layout.ResumeLayout();
        card.ResumeLayout();
        return card.ShowDialog();
    }

    public static string? Choose(string standard)
    {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        var answer = ShowCard(standard);
        if (answer == DialogResult.OK)
            return standard;
        if (answer != DialogResult.Continue)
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
