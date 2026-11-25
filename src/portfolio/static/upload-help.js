(async () => {
  const target = document.getElementById("schema");
  try {
    const response = await fetch("/api/catalog");
    if (!response.ok) throw new Error("Не удалось прочитать каталог");
    const catalog = await response.json();
    document.getElementById("statuses").textContent =
      catalog.lifecycle.active + " / " + catalog.lifecycle.closed;
    target.replaceChildren();
    for (const table of Object.values(catalog.tables)) {
      const title = document.createElement("h3");
      title.textContent = table.name + ".csv · ключ: " +
        table.key.map(key => table.fields[key].name).join(" + ");
      const grid = document.createElement("table");
      const head = document.createElement("thead"), tr = document.createElement("tr");
      for (const text of ["Поле","Тип","Обязательно","Описание"]) {
        const th=document.createElement("th");th.textContent=text;tr.append(th);
      }
      head.append(tr);grid.append(head);
      const body=document.createElement("tbody");
      for (const field of Object.values(table.fields)) {
        const row=document.createElement("tr");
        for (const value of [field.name,field.type,field.required?"да":"нет",field.title]) {
          const cell=document.createElement("td");cell.textContent=value;row.append(cell);
        }
        body.append(row);
      }
      grid.append(body);target.append(title,grid);
    }
  } catch (error) { target.textContent=error.message; }
})();
