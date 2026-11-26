-- Green Effect Studio: drop videos on the icon, or double-click to pick one.
-- Work happens in the background; progress shows as Mac notifications.
on run
	set theFiles to choose file with prompt "Pick your podcast recording" of type {"public.movie"} with multiple selections allowed
	processFiles(theFiles)
end run

on open theFiles
	processFiles(theFiles)
end open

on processFiles(theFiles)
	set cmd to "bash ~/GreenEffectStudio/run.sh"
	set n to 0
	repeat with f in theFiles
		set cmd to cmd & " " & quoted form of (POSIX path of f)
		set n to n + 1
	end repeat
	do shell script "nohup " & cmd & " >/dev/null 2>&1 &"
	if n is 1 then
		set msg to "Got it! Your episode is being made in the background."
	else
		set msg to "Got it! Your " & n & " episodes are being made in the background, one after another."
	end if
	display dialog msg & return & return & "You'll get a notification at each step, and the finished folder opens next to your video when it's done (about 5–10 minutes per episode). Keep your Mac open and plugged in." with title "Green Effect Studio" buttons {"OK"} default button 1 giving up after 20
end processFiles
