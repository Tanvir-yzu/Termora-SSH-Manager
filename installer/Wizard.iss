{ Presentation only. Keep navigation, file operations and restart choices with Setup. }
type
  TCurve = record
    X0, Y0, X1, Y1, X2, Y2, X3, Y3: Integer;
  end;

var
  Waves: TBitmapImage;
  Buffer: TBitmap;
  Percent: TNewStaticText;
  AnimationTimer, AnimationCallback: LongWord;

function PolyBezier(DC: Integer; var Points: TCurve; Count: Integer): BOOL;
  external 'PolyBezier@gdi32.dll stdcall';
function SetStretchBltMode(DC, Mode: Integer): Integer;
  external 'SetStretchBltMode@gdi32.dll stdcall';
function StretchBlt(DC, X, Y, W, H, SourceDC, SX, SY, SW, SH, Op: Integer): BOOL;
  external 'StretchBlt@gdi32.dll stdcall';
function SetTimer(Window, ID, Interval, Callback: LongWord): LongWord;
  external 'SetTimer@user32.dll stdcall';
function KillTimer(Window, ID: LongWord): BOOL;
  external 'KillTimer@user32.dll stdcall';
function SystemParametersInfo(Action, Param: Cardinal; var Value: Integer; Flags: Cardinal): BOOL;
  external 'SystemParametersInfoW@user32.dll stdcall';

procedure DrawWaves(Tick: Cardinal);
var
  C: TCanvas;
  Curve: TCurve;
  W, H, I, Offset, Phase: Integer;
begin
  W := Buffer.Width;
  H := Buffer.Height;
  C := Buffer.Canvas;
  C.Brush.Color := $20110B;
  C.Pen.Color := C.Brush.Color;
  C.Rectangle(0, 0, W, H);

  { A smooth six-second loop driven by the system clock, independent of copy speed. }
  Phase := Round(Abs(Integer(Tick mod 6000) - 3000)) - 1500;
  Offset := MulDiv(Phase * (3000 - Round(Abs(Phase))), H, 9000000);
  C.Pen.Width := 2;
  for I := 0 to 14 do begin
    Curve.X0 := 0;
    Curve.X1 := W div 6;
    Curve.X2 := W div 5;
    Curve.X3 := W div 2 - H * 3 div 10;
    Curve.Y0 := H div 5 + I * H div 25 + Offset div 2;
    Curve.Y1 := H - I * H div 19 - Offset;
    Curve.Y2 := H div 6 + I * H div 22 + Offset;
    Curve.Y3 := H div 2 + (I - 7) * H div 180;
    C.Pen.Color := $D6B72C - I * $090A01;
    PolyBezier(C.Handle, Curve, 4);

    Curve.X0 := W;
    Curve.X1 := W - Curve.X1;
    Curve.X2 := W - Curve.X2;
    Curve.X3 := W - Curve.X3;
    Curve.Y0 := H - Curve.Y0;
    Curve.Y1 := H - Curve.Y1;
    Curve.Y2 := H - Curve.Y2;
    Curve.Y3 := H - Curve.Y3;
    C.Pen.Color := $FA809A - I * $0B0608;
    PolyBezier(C.Handle, Curve, 4);
  end;
  { Downsample the curves with HALFTONE filtering for smooth edges. }
  SetStretchBltMode(Waves.Bitmap.Canvas.Handle, 4);
  StretchBlt(Waves.Bitmap.Canvas.Handle, 0, 0, Waves.Width, Waves.Height,
    C.Handle, 0, 0, W, H, $00CC0020);
  Waves.Invalidate;
end;

procedure Animate(Window, Message, ID, Tick: LongWord);
begin
  if (ID = AnimationTimer) and (WizardForm <> nil) and WizardForm.Visible then
    DrawWaves(Tick);
end;

procedure StopAnimation;
begin
  if AnimationTimer <> 0 then begin
    KillTimer(0, AnimationTimer);
    AnimationTimer := 0;
  end;
end;

procedure DeinitializeSetup;
begin
  StopAnimation;
  if Buffer <> nil then Buffer.Free;
end;

procedure Muted(Text: TNewStaticText);
begin
  Text.StyleElements := [seClient, seBorder];
  Text.Font.Color := $DDC6AF;
end;

procedure InitializeWizard;
var
  Motion: Integer;
  Version: TNewStaticText;
begin
  if WizardSilent then exit;
  if HighContrastActive then begin
    WizardForm.WizardBitmapImage.Height := WizardForm.WizardBitmapImage.Width;
    WizardForm.WizardBitmapImage2.Height := WizardForm.WizardBitmapImage2.Width;
    exit;
  end;
  with WizardForm do begin
    PageNameLabel.Font.Size := 13;
    PageNameLabel.Height := ScaleY(22);
    PageNameLabel.Left := PageDescriptionLabel.Left;
    PageDescriptionLabel.Top := PageNameLabel.Top + ScaleY(23);
    Muted(PageDescriptionLabel);
    Muted(WelcomeLabel2);
    Muted(FinishedLabel);
    Muted(FilenameLabel);
    WizardSmallBitmapImage.SetBounds(MainPanel.ClientWidth - PageNameLabel.Left - ScaleX(42),
      ScaleY(8), ScaleX(42), ScaleX(42));
    BackButton.Left := NextButton.Left - BackButton.Width - (CancelButton.Left - NextButton.Left - NextButton.Width);
    Version := TNewStaticText.Create(WizardForm);
    Version.Parent := WizardForm;
    Version.Caption := 'Termora  {#AppVersion}';
    Version.Left := ScaleX(18);
    Version.Top := NextButton.Top + (NextButton.Height - Version.Height) div 2;
    Muted(Version);
  end;
  Buffer := TBitmap.Create;
  Waves := TBitmapImage.Create(WizardForm);
  Waves.AutoSize := False;
  Percent := TNewStaticText.Create(WizardForm);
  Percent.Parent := WizardForm.InstallingPage;
  Percent.AutoSize := False;
  Percent.Alignment := taRightJustify;
  Percent.Font.Style := [fsBold];
  Percent.Caption := '0%';
  { SPI_GETCLIENTAREAANIMATION respects the Windows animation preference. }
  if SystemParametersInfo($1042, 0, Motion, 0) then
    if Motion <> 0 then
    AnimationCallback := CreateCallback(@Animate);
end;

procedure ShowBrand(Page: TNewNotebookPage; Logo: TBitmapImage; Top, Height: Integer);
var
  Side: Integer;
begin
  Waves.Parent := Page;
  Waves.SetBounds(0, Top, Page.ClientWidth, Height);
  Waves.Bitmap.Width := Waves.Width;
  Waves.Bitmap.Height := Height;
  Buffer.Width := Waves.Width * 2;
  Buffer.Height := Height * 2;
  Waves.SendToBack;
  DrawWaves(0);
  Side := Height * 2 div 3;
  Logo.Parent := Page;
  Logo.Stretch := True;
  Logo.SetBounds((Page.ClientWidth - Side) div 2, Top + (Height - Side) div 2, Side, Side);
  if AnimationCallback <> 0 then
    AnimationTimer := SetTimer(0, 0, 40, AnimationCallback);
end;

procedure CenterLabel(LabelControl: TNewStaticText; Top, Size: Integer);
var
  Margin: Integer;
begin
  Margin := ScaleX(24);
  LabelControl.AutoSize := False;
  LabelControl.Caption := Trim(LabelControl.Caption);
  LabelControl.Alignment := taCenter;
  LabelControl.Font.Size := Size;
  LabelControl.SetBounds(Margin, Top, LabelControl.Parent.ClientWidth - 2 * Margin, ScaleY(32));
  if Size > 15 then
    LabelControl.Height := ScaleY(35)
  else
    LabelControl.AdjustHeight;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  H, Y: Integer;
begin
  if Waves = nil then exit;
  StopAnimation;
  with WizardForm do begin
    WizardSmallBitmapImage.Visible := CurPageID <> wpInstalling;
    if CurPageID = wpWelcome then begin
      H := WelcomePage.ClientHeight;
      ShowBrand(WelcomePage, WizardBitmapImage, H div 6, H * 2 div 5);
      CenterLabel(WelcomeLabel1, H * 3 div 5, 21);
      CenterLabel(WelcomeLabel2, WelcomeLabel1.Top + WelcomeLabel1.Height + ScaleY(6), 11);
    end else if CurPageID = wpInstalling then begin
      H := InstallingPage.ClientHeight;
      ShowBrand(InstallingPage, WizardBitmapImage, 0, H div 2);
      StatusLabel.Top := H * 3 div 5;
      StatusLabel.Width := ProgressGauge.Width - ScaleX(55);
      Percent.SetBounds(ProgressGauge.Left + StatusLabel.Width, StatusLabel.Top,
        ScaleX(55), StatusLabel.Height);
      ProgressGauge.Top := StatusLabel.Top + StatusLabel.Height + ScaleY(8);
      FilenameLabel.Top := ProgressGauge.Top + ProgressGauge.Height + ScaleY(8);
    end else if CurPageID = wpFinished then begin
      H := FinishedPage.ClientHeight;
      ShowBrand(FinishedPage, WizardBitmapImage2, H div 14, H div 3);
      CenterLabel(FinishedHeadingLabel, H * 5 div 12, 20);
      CenterLabel(FinishedLabel, FinishedHeadingLabel.Top + FinishedHeadingLabel.Height + ScaleY(8), 10);
      Y := FinishedLabel.Top + FinishedLabel.Height + ScaleY(12);
      RunList.SetBounds((FinishedPage.ClientWidth - ScaleX(96)) div 2, Y,
        ScaleX(124), H - Y);
      YesRadio.Top := Y;
      NoRadio.Top := Y + YesRadio.Height + ScaleY(4);
    end;
  end;
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  if (Percent <> nil) and (MaxProgress > 0) then
    Percent.Caption := IntToStr(MulDiv(CurProgress, 100, MaxProgress)) + '%';
end;
