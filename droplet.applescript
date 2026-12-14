-- Green Effect Studio app (1.7.1). This app is a fixed launcher: it never needs rebuilding.
-- What it does lives in ~/GreenEffectStudio/launcher.applescript, which updates replace safely.
-- Do not change this file unless you must: a change makes every Mac rebuild its app.
on run
	launch({})
end run

on open theFiles
	launch(theFiles)
end open

on launch(theFiles)
	set src to (POSIX path of (path to home folder)) & "GreenEffectStudio/launcher.applescript"
	try
		run script (POSIX file src) with parameters {theFiles}
	on error errMsg number errNum
		if errNum is -128 then return
		-- Fallback if the launcher script can't run: start the studio directly (no files = progress window).
		set cmd to "nohup bash ~/GreenEffectStudio/run.sh"
		repeat with f in theFiles
			set cmd to cmd & " " & quoted form of (POSIX path of f)
		end repeat
		do shell script cmd & " >/dev/null 2>&1 &"
	end try
end launch
