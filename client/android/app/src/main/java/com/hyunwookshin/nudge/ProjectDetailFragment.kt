package com.hyunwookshin.nudge

import android.content.Context
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.core.graphics.ColorUtils
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.LinearSmoothScroller
import androidx.recyclerview.widget.RecyclerView
import com.google.android.material.snackbar.Snackbar
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import retrofit2.Call
import retrofit2.Callback
import retrofit2.Response
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

/**
 * One project on its own page: its details on top (type, dates, where it stands, notes, how many
 * events) and below it only that project's events, past ones included. Back returns to the Projects list.
 */
class ProjectDetailFragment : Fragment(), Refreshable {

    private lateinit var pictureHeader: PictureHeader

    /** The picture card in front of the events: the picture with an edit button, or "+ Add a picture". */
    private class PictureHeader(private val onEdit: () -> Unit) : RecyclerView.Adapter<PictureHeader.VH>() {
        var image: String = ""
            set(value) { if (field != value) { field = value; notifyItemChanged(0) } }

        class VH(view: View) : RecyclerView.ViewHolder(view) {
            val picture: ImageView = view.findViewById(R.id.pictureImage)
            val empty: View = view.findViewById(R.id.pictureEmpty)
            val edit: View = view.findViewById(R.id.pictureEdit)
        }

        override fun onCreateViewHolder(parent: ViewGroup, viewType: Int) =
            VH(LayoutInflater.from(parent.context).inflate(R.layout.item_project_picture, parent, false))

        override fun getItemCount() = 1

        override fun onBindViewHolder(holder: VH, position: Int) {
            val has = image.isNotEmpty()
            holder.picture.visibility = if (has) View.VISIBLE else View.GONE
            holder.empty.visibility = if (has) View.GONE else View.VISIBLE
            holder.edit.visibility = if (has) View.VISIBLE else View.GONE
            holder.edit.setOnClickListener { onEdit() }
            holder.empty.setOnClickListener { onEdit() }
            holder.picture.setImageDrawable(null)
            if (has) ProjectPictures.load(ProjectPictures.url(image), holder.picture) { holder.picture.setImageBitmap(it) }
            else ProjectPictures.forget(holder.picture)
        }
    }

    /** A grid of the pictures offered for the project's type; choosing one saves it. */
    private fun openPicturePicker() {
        if (isOffline) {
            Toast.makeText(requireContext(), "Changing the picture needs a connection", Toast.LENGTH_SHORT).show()
            return
        }
        val api = ApiClient.getClient().create(ApiService::class.java)
        api.projectPictures(project.ProjectType).enqueue(object : Callback<ProjectPicturesResponse> {
            override fun onResponse(call: Call<ProjectPicturesResponse>, response: Response<ProjectPicturesResponse>) {
                if (!isAdded) return
                val pictures = response.body()?.images
                if (!response.isSuccessful || pictures == null) {
                    Toast.makeText(requireContext(), "Couldn't load the pictures", Toast.LENGTH_SHORT).show()
                    return
                }
                showPicturePicker(pictures)
            }
            override fun onFailure(call: Call<ProjectPicturesResponse>, t: Throwable) {
                if (isAdded) Toast.makeText(requireContext(), "You're offline", Toast.LENGTH_SHORT).show()
            }
        })
    }

    private fun showPicturePicker(pictures: List<ProjectPicture>) {
        val ctx = requireContext()
        val density = resources.displayMetrics.density
        val choices = pictures.map { it.name } + ""          // "" = no picture
        val grid = RecyclerView(ctx).apply {
            layoutManager = androidx.recyclerview.widget.GridLayoutManager(ctx, 2)
            setPadding((16 * density).toInt(), (8 * density).toInt(), (16 * density).toInt(), 0)
        }
        val dialog = com.google.android.material.dialog.MaterialAlertDialogBuilder(ctx, R.style.RoundedMaterialDialog)
            .setTitle("Choose a picture")
            .setView(grid)
            .setNegativeButton("Cancel", null)
            .create()
        val accent = CardStyle.accentFor(ctx, project, CardStyle.iconFor(project))
        grid.adapter = object : RecyclerView.Adapter<RecyclerView.ViewHolder>() {
            override fun getItemCount() = choices.size
            override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): RecyclerView.ViewHolder {
                val cell = com.google.android.material.card.MaterialCardView(ctx).apply {
                    layoutParams = ViewGroup.MarginLayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, (76 * density).toInt())
                        .apply { setMargins((4 * density).toInt(), (4 * density).toInt(), (4 * density).toInt(), (4 * density).toInt()) }
                    radius = 10 * density
                    cardElevation = 0f
                }
                cell.addView(ImageView(ctx).apply { scaleType = ImageView.ScaleType.CENTER_CROP })
                cell.addView(TextView(ctx).apply {
                    gravity = android.view.Gravity.CENTER
                    text = "No picture"
                    setTextColor(ContextCompat.getColor(ctx, R.color.colorTextSecondary))
                })
                return object : RecyclerView.ViewHolder(cell) {}
            }
            override fun onBindViewHolder(holder: RecyclerView.ViewHolder, position: Int) {
                val cell = holder.itemView as com.google.android.material.card.MaterialCardView
                val image = cell.getChildAt(0) as ImageView
                val label = cell.getChildAt(1) as TextView
                val name = choices[position]
                cell.strokeWidth = if (name == project.Image.orEmpty()) (3 * density).toInt() else (1 * density).toInt()
                cell.strokeColor = if (name == project.Image.orEmpty()) accent else ContextCompat.getColor(ctx, R.color.card_stroke)
                label.visibility = if (name.isEmpty()) View.VISIBLE else View.GONE
                image.setImageDrawable(null)
                if (name.isNotEmpty()) ProjectPictures.load(ProjectPictures.url(name, thumb = true), image) { image.setImageBitmap(it) }
                cell.setOnClickListener {
                    dialog.dismiss()
                    savePicture(name)
                }
            }
        }
        dialog.show()
    }

    private fun savePicture(name: String) {
        val api = ApiClient.getClient().create(ApiService::class.java)
        api.setProjectImage(SetProjectImageRequest(project.Id, name)).enqueue(object : Callback<MessageResponse> {
            override fun onResponse(call: Call<MessageResponse>, response: Response<MessageResponse>) {
                if (!isAdded) return
                if (!response.isSuccessful) {
                    Toast.makeText(requireContext(), "Couldn't change the picture", Toast.LENGTH_SHORT).show()
                    return
                }
                project = project.copy(Image = name)
                pictureHeader.image = name          // the main list picks it up when it reloads
            }
            override fun onFailure(call: Call<MessageResponse>, t: Throwable) {
                if (isAdded) Toast.makeText(requireContext(), "You're offline", Toast.LENGTH_SHORT).show()
            }
        })
    }

    companion object {
        private const val HEADER_ROWS = 1     // the picture card in front of the events
        private const val ARG_PROJECT = "project"
        private const val ARG_IS_OFFLINE = "is_offline"

        // remembered across project pages for the life of the app
        private var calendarShown = false

        fun newInstance(project: Reminder, isOffline: Boolean = false): ProjectDetailFragment =
            ProjectDetailFragment().apply {
                arguments = Bundle().apply {
                    putParcelable(ARG_PROJECT, project)
                    putBoolean(ARG_IS_OFFLINE, isOffline)
                }
            }
    }

    private var callback: ReminderCallback? = null
    private lateinit var project: Reminder
    private lateinit var adapter: ReminderAdapter
    private lateinit var emptyText: TextView
    private lateinit var offlineBanner: TextView
    private var isOffline = false
    private var eventCount = 0
    private var events: List<Reminder> = emptyList()
    private lateinit var calendar: MiniCalendarAdapter
    private lateinit var calendarMonth: TextView
    private lateinit var recyclerView: RecyclerView
    private var calAnchor: LocalDate = LocalDate.now()

    override fun onAttach(context: Context) {
        super.onAttach(context)
        callback = context as? ReminderCallback
    }

    override fun onDetach() {
        super.onDetach()
        callback = null
    }

    override fun onCreateView(inflater: LayoutInflater, container: ViewGroup?, savedInstanceState: Bundle?): View =
        inflater.inflate(R.layout.fragment_project_detail, container, false)

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)
        project = requireArguments().getParcelable(ARG_PROJECT)!!
        isOffline = requireArguments().getBoolean(ARG_IS_OFFLINE, false)
        emptyText = view.findViewById(R.id.emptyText)
        offlineBanner = view.findViewById(R.id.offlineBanner)

        view.findViewById<View>(R.id.goBackButton).setOnClickListener { parentFragmentManager.popBackStack() }
        view.findViewById<View>(R.id.editProjectButton).setOnClickListener { callback?.onEditReminder(project, isOffline) }
        view.findViewById<View>(R.id.agentButton).setOnClickListener {
            if (isOffline) {
                android.widget.Toast.makeText(requireContext(), "Connecting an agent needs a connection", android.widget.Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            val accent = CardStyle.accentFor(requireContext(), project, CardStyle.iconFor(project))
            ConnectAgentSheet(requireContext(), project, accent) { refresh() }.show()
        }

        view.findViewById<View>(R.id.addEventButton).setOnClickListener {
            parentFragmentManager.beginTransaction()
                .replace(R.id.fragment_container, ReminderFragment.newInstanceForProject(project, isOffline))
                .addToBackStack(null)
                .commit()
        }

        adapter = ReminderAdapter().apply {
            mode = ReminderAdapter.Mode.PROJECT_EVENTS
            callback?.let { setReminderCallback(it) }
            // the "+" here moves an event to another project or takes it out of this one
            onAddToProject = { event ->
                ProjectMembership.openAddToProject(this@ProjectDetailFragment, event, isOffline) { refresh() }
            }
        }
        recyclerView = view.findViewById(R.id.recyclerView)
        recyclerView.layoutManager = LinearLayoutManager(context)
        // the project's picture is the first card, in front of its events
        pictureHeader = PictureHeader { openPicturePicker() }
        recyclerView.adapter = androidx.recyclerview.widget.ConcatAdapter(pictureHeader, adapter)
        recyclerView.addItemDecoration(DaySeparatorDecoration(requireContext(), adapter))
        adapter.attachSwipeToDelete(recyclerView)

        setupCalendar(view)
        view.findViewById<View>(R.id.scrollNextPill).setOnClickListener { scrollToNextEvent() }
        showOffline(isOffline)
        bindHeader()
        loadCached()
        refresh()
    }

    /** The list page's calendar, fed only this project's events; the project's span is its band. */
    private fun setupCalendar(view: View) {
        calendarMonth = view.findViewById(R.id.miniCalendarMonth)
        val rv = view.findViewById<RecyclerView>(R.id.miniCalendarRv)
        rv.layoutManager = androidx.recyclerview.widget.GridLayoutManager(requireContext(), 7)
        calendar = MiniCalendarAdapter(onDayClick = { day ->
            if (java.time.YearMonth.from(day) != java.time.YearMonth.from(calAnchor)) calAnchor = day   // a neighbouring month's day: move there
            renderCalendar()
            val key = day.toString()
            val idx = events.sortedBy { it.Time }.indexOfFirst { it.Time.take(10) >= key }
            if (idx >= 0) recyclerView.post { (recyclerView.layoutManager as LinearLayoutManager).scrollToPositionWithOffset(idx + HEADER_ROWS, 0) }
        })
        rv.adapter = calendar
        rv.addItemDecoration(ProjectBandDecoration(requireContext(), calendar))
        view.findViewById<View>(R.id.miniCalPrev).setOnClickListener { calAnchor = calAnchor.plusMonths(-1).withDayOfMonth(10); renderCalendar() }
        view.findViewById<View>(R.id.miniCalNext).setOnClickListener { calAnchor = calAnchor.plusMonths(1).withDayOfMonth(10); renderCalendar() }
        calAnchor = startingAnchor()
        renderCalendar()

        // the calendar takes the details card's place so the events list keeps its room
        val container = view.findViewById<View>(R.id.miniCalendarContainer)
        val headerCard = view.findViewById<View>(R.id.headerCard)
        val pill = view.findViewById<com.google.android.material.button.MaterialButton>(R.id.calendarTogglePill)
        fun applyVisibility() {
            container.visibility = if (calendarShown) View.VISIBLE else View.GONE
            headerCard.visibility = if (calendarShown) View.GONE else View.VISIBLE
            pill.text = if (calendarShown) "Show Summary" else "Show Calendar"
        }
        applyVisibility()
        pill.setOnClickListener { calendarShown = !calendarShown; applyVisibility() }
    }

    private fun scrollToNextEvent() {
        val now = LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss"))
        val idx = events.sortedBy { it.Time }.indexOfFirst { it.Time >= now }
        if (idx < 0) {
            Toast.makeText(requireContext(), "No upcoming events", Toast.LENGTH_SHORT).show()
            return
        }
        val scroller = object : LinearSmoothScroller(requireContext()) {
            override fun getVerticalSnapPreference() = SNAP_TO_START
        }
        scroller.targetPosition = idx + HEADER_ROWS
        recyclerView.layoutManager?.startSmoothScroll(scroller)
    }

    /** Today while the project is running, else the project's first day (the month worth looking at). */
    private fun startingAnchor(): LocalDate {
        val start = runCatching { LocalDate.parse(project.Time.take(10)) }.getOrNull() ?: return LocalDate.now()
        val end = runCatching { LocalDate.parse(project.EndDate) }.getOrNull() ?: return start
        val today = LocalDate.now()
        return if (today.isBefore(start)) start else if (today.isAfter(end)) start else today
    }

    private fun renderCalendar() {
        if (view == null) return
        calendar.submit(MiniCalendarMath.buildDays(events, calAnchor))
        calendarMonth.text = calAnchor.format(java.time.format.DateTimeFormatter.ofPattern("MMMM yyyy"))
        val start = runCatching { LocalDate.parse(project.Time.take(10)) }.getOrNull()
        val end = runCatching { LocalDate.parse(project.EndDate) }.getOrNull()
        val ctx = requireContext()
        calendar.setBands(
            if (start != null && end != null)
                listOf(ProjectBand(start, end, CardStyle.accentFor(ctx, project, CardStyle.iconFor(project))))
            else emptyList()
        )
    }

    private fun dao() = AppDb.get(requireContext()).reminderDao()

    private fun bindHeader() {
        pictureHeader.image = project.Image.orEmpty()
        val root = requireView()
        val ctx = requireContext()
        val icon = CardStyle.iconFor(project)
        val accent = CardStyle.accentFor(ctx, project, icon)

        root.findViewById<TextView>(R.id.projectTitle).text = project.Title
        root.findViewById<View>(R.id.headerAccent).setBackgroundColor(accent)
        CardStyle.styleIcon(root.findViewById<ImageView>(R.id.typeIcon), icon, accent)

        val start = runCatching { LocalDate.parse(project.Time.take(10)) }.getOrNull()
        val end = runCatching { LocalDate.parse(project.EndDate) }.getOrNull()
        val range = root.findViewById<TextView>(R.id.rangeLabel)
        val status = root.findViewById<TextView>(R.id.statusLabel)
        if (start != null && end != null) {
            range.text = ProjectInfo.rangeLabel(start, end, LocalDate.now())
            status.text = ProjectInfo.status(start, end, LocalDate.now())
        } else {
            range.text = ""
            status.text = ""
        }
        val density = resources.displayMetrics.density
        range.background = GradientDrawable().apply {
            cornerRadius = 100f * density
            setColor(ColorUtils.setAlphaComponent(accent, 0x2E))
        }

        val notes = root.findViewById<TextView>(R.id.descriptionLabel)
        notes.text = project.Description
        notes.visibility = if (project.Description.isBlank()) View.GONE else View.VISIBLE
        root.findViewById<TextView>(R.id.eventCountLabel).text = countLine()
    }

    /** "41 days · 2 events" (the length lives here so the date pill fits on one line). */
    private fun countLine(): String {
        val start = runCatching { LocalDate.parse(project.Time.take(10)) }.getOrNull()
        val end = runCatching { LocalDate.parse(project.EndDate) }.getOrNull()
        val count = ProjectInfo.eventCountLabel(eventCount)
        return if (start != null && end != null) "${ProjectInfo.durationLabel(start, end)}  ·  $count" else count
    }

    private fun showEvents(events: List<Reminder>) {
        this.events = events
        eventCount = events.size
        adapter.setReminders(events.sortedBy { it.Time })
        renderCalendar()
        emptyText.visibility = if (events.isEmpty()) View.VISIBLE else View.GONE
        view?.findViewById<TextView>(R.id.eventCountLabel)?.text = countLine()
    }

    private fun showOffline(offline: Boolean) {
        isOffline = offline
        adapter.setOfflineMode(offline)
        offlineBanner.visibility = if (offline) View.VISIBLE else View.GONE
    }

    private fun loadCached() {
        viewLifecycleOwner.lifecycleScope.launch(Dispatchers.IO) {
            val cached = dao().getByParent(project.Id).map { it.toDomain() }
            withContext(Dispatchers.Main) { if (isAdded && view != null) showEvents(cached) }
        }
    }

    /** Reloads the project and its events (past ones too) from the server; keeps a copy for offline. */
    override fun refresh() {
        val apiService = ApiClient.getClient().create(ApiService::class.java)
        apiService.getReminders(parent = project.Id).enqueue(object : Callback<ReminderResponse> {
            override fun onResponse(call: Call<ReminderResponse>, response: Response<ReminderResponse>) {
                if (!isAdded || view == null) return
                if (response.code() == 404) {
                    // deleted elsewhere
                    Snackbar.make(requireView(), "This project no longer exists", Snackbar.LENGTH_SHORT).show()
                    parentFragmentManager.popBackStack()
                    return
                }
                val body = response.body()
                if (!response.isSuccessful || body == null) {
                    showOffline(true)
                    return
                }
                showOffline(false)
                body.project?.let { project = it; bindHeader(); renderCalendar() }
                // an older server ignores ?parent= and sends everything: only keep this project's events
                val events = body.reminders.filter { it.ParentId == project.Id }
                showEvents(events)
                viewLifecycleOwner.lifecycleScope.launch(Dispatchers.IO) {
                    dao().upsertAll((listOf(project) + events).map { it.toEntity() })
                }
            }

            override fun onFailure(call: Call<ReminderResponse>, t: Throwable) {
                if (isAdded && view != null) showOffline(true)
            }
        })
    }
}
