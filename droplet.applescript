-- Green Effect Studio: drop videos on the icon, or double-click to pick one or check progress.
-- Work happens in the background; a progress window opens in your browser.
on run
	set choice to button returned of (display dialog "Make an episode, or check on the one that's running?" with title "Green Effect Studio" buttons {"Show progress", "Pick a video…"} default button 2)
	if choice is "Show progress" then
		do shell script "nohup bash ~/GreenEffectStudio/run.sh >/dev/null 2>&1 &"
	else
		set theFiles to choose file with prompt "Pick your podcast recording" of type {"public.movie"} with multiple selections allowed
		processFiles(theFiles)
	end if
end run

on open theFiles
	processFiles(theFiles)
end open

on processFiles(theFiles)
	set cmd to "bash ~/GreenEffectStudio/run.sh"
	repeat with f in theFiles
		set cmd to cmd & " " & quoted form of (POSIX path of f)
	end repeat
	-- run.sh opens the progress window in the browser within a few seconds.
	do shell script "nohup " & cmd & " >/dev/null 2>&1 &"
end processFiles
