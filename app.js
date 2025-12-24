async function loadTeams() {
    try {
        const res = await fetch("/api/teams");

        if (!res.ok) {
            console.error("Ошибка загрузки:", res.status);
            return;
        }

        const data = await res.json();
        const tbody = document.getElementById("teams");

        if (!tbody) return;

        tbody.innerHTML = "";

        data.forEach(team => {
            const tr = document.createElement("tr");

            const tdId = document.createElement("td");
            tdId.textContent = team.id;

            const tdTitle = document.createElement("td");
            tdTitle.textContent = team.title;

            const tdMembers = document.createElement("td");
            tdMembers.textContent = team.members || "—";

            const tdCount = document.createElement("td");
            tdCount.textContent = `${team.count}/2`;

            const tdCoords = document.createElement("td");
            tdCoords.textContent = team.coords ?? "—";

            tr.append(
                tdId,
                tdTitle,
                tdMembers,
                tdCount,
                tdCoords
            );

            tbody.appendChild(tr);
        });

    } catch (err) {
        console.error("Не удалось загрузить команды:", err);
    }
}

/* старт после загрузки DOM */
document.addEventListener("DOMContentLoaded", () => {
    loadTeams();
    setInterval(loadTeams, 3000);
});
