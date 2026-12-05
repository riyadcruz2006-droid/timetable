document.addEventListener('DOMContentLoaded', function () {
    const teacherFilter = document.getElementById('filter-teacher');
    const recordRows = document.querySelectorAll(
        '.records-table tbody tr[data-absent-teacher]'
    );
    const noMatchingRecords = document.getElementById('no-matching-records');

    if (!teacherFilter || recordRows.length === 0) {
        return;
    }

    teacherFilter.addEventListener('change', function () {
        const selectedTeacherId = teacherFilter.value;
        let visibleRecords = 0;

        recordRows.forEach(function (row) {
            const matchesTeacher = !selectedTeacherId
                || row.dataset.absentTeacher === selectedTeacherId
                || row.dataset.substituteTeacher === selectedTeacherId;
            row.hidden = !matchesTeacher;
            if (matchesTeacher) {
                visibleRecords += 1;
            }
        });

        if (noMatchingRecords) {
            noMatchingRecords.hidden = !selectedTeacherId || visibleRecords > 0;
        }
    });
});
